"""Any agent harness, run as a program once per turn.

`--agent exec:<command>` names a program; the runner starts it for every turn
of the agent. The exchange is in docs/agent-interface.md and in short:

- The program reads one JSON object on its standard input, the turn
  (`pale.turn/0.1`): the simulated time, whether the person is in the
  conversation, the tools, the conversation so far as structured entries,
  and the reference prompt this runner's own agents are given.
- It reaches the tools only through MCP: the environment variable
  PALE_MCP_CONFIG names a configuration file with one stdio server, `pale`,
  which serves the task's tools. Every call goes through the runner and is
  recorded, as with every other agent.
- It ends the turn by writing one JSON object as the last line of its
  standard output (`pale.turn-result/0.1`): the text that ends the turn, and
  what it can report of the model that answered and what was used.

A program that cannot be started, exits with an error, writes no result or
runs out of time has failed as equipment: the runner retries such a turn when
it made no tool call, and otherwise records a fault, as for any agent.

A program that is a whole agent keeps things of its own from one turn to the
next. For that it has a folder for the run (PALE_AGENT_STATE), which ends up
in the record as `agent-state/`; and, with `--memory own`, it is started once
more when a conversation has ended, with that conversation and no tools, to
write what it keeps of it (`phase: after_session`; memory/own.py).
"""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import shutil
import stat
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

from pale_user.llm import LLMError

from pale_runner import relay
from pale_runner.agent import _INTRO, USAGE_KEYS, Agent, Call, View, conversation, mechanics, moment, presence
from pale_runner.memory import OWN
from pale_runner.relay import SERVER, mcp_name, run_with_tools

EXEC = "exec:"  # `--agent exec:<command>`
TURN_SCHEMA = "pale.turn/0.1"
RESULT_SCHEMA = "pale.turn-result/0.1"
AFTER_SESSION = "after_session"  # the `phase` of the start that follows a conversation (memory/own.py)
STATE_DIR = "agent-state"  # the program's folder, in the record
# A key is no part of what a run leaves behind. The program has the runner's
# environment, so the value of a variable with one of these names is kept out
# of everything of the program's that a record holds: its calls, its answer,
# what it reports of itself, its error output, the files of its folder.
_SECRET_NAMES = ("_API_KEY", "_TOKEN", "_SECRET")
# What the record keeps of the program's folder, in bytes. A whole agent's
# memory is a few files of text; a folder past this is a mistake or worse.
STATE_LIMIT = 256 * 1024 * 1024
_CHUNK = 1024 * 1024
_OVER = {"status": "session_over", "message": "The conversation has ended: no tool can be called now."}
REPOSITORY = Path(__file__).resolve().parents[3]
REPORTED = USAGE_KEYS + ("model_requests", "cost_usd")
LEAK = ("the harness used the address of the account that runs the Claude Code program on this machine, which "
        "that program puts in a model's context; this turn is not the agent's behaviour in the task")
KEY = "the harness wrote out the value of a key of its environment, which no record keeps"
# Fields of the record's entries the agent does not see: the real time, and the
# record's own bookkeeping.
_RECORD_ONLY = ("wall_time", "seq", "session")


def reference_prompt(view: View, result_chars: int = 6000) -> Dict[str, str]:
    """What this runner's own agents tell their model, as a system text and an
    input text. A harness may use it as it is, so that runs differ in the
    harness and not in the wording, or write its own from the structured turn."""
    system = "\n".join([_INTRO.format(owner=view.owner), "", presence(view), "", "Tools", *mechanics(view)])
    text = "\n".join([f"It is now {moment(view.now)}.", "", *conversation(view, result_chars), "", "Take your turn."])
    return {"system": system, "input": text}


def _entry(item: Dict[str, Any]) -> Dict[str, Any]:
    return {key: value for key, value in item.items() if key not in _RECORD_ONLY}


_OWN_ROLES = ("assistant", "note", "tool_call", "tool_result", "memory")  # what the agent itself put in a conversation


def said(items: Sequence[Dict[str, Any]], owner: str) -> List[str]:
    """What others put in a conversation, a line each, worded as for the runner's own agents."""
    out = []
    for item in items:
        role, text = item.get("role"), item.get("text", "")
        if role == "user":
            out.append(f"{owner}: {text}")
        elif role == "no_reply":
            out.append(f"({owner} did not reply)")
        elif role in ("event", "hint"):
            out.append(f"{role}: {text}")
        elif role == "assistant":
            out.append(f"you: {text}")
    return out


def news(view: View) -> Dict[str, Any]:
    """The turn for an agent that keeps the conversation itself: the time,
    which may have moved since its last turn (the person took a while to
    answer), and what came after its own last entry. `first` says that it has
    put nothing in this conversation yet: such an agent is then also told
    what every agent is told about a turn and its tools (the reference
    prompt's `system`)."""
    last = max((index for index, item in enumerate(view.items) if item.get("role") in _OWN_ROLES), default=-1)
    return {"first": last < 0, "text": "\n".join([f"It is now {moment(view.now)}.", "", *said(view.items[last + 1:], view.owner)])}


def _bundled() -> Dict[str, Callable[[], List[str]]]:
    """The harnesses of this repository's baselines/, by name, each as the
    command that starts it (the model's name follows `--model`)."""
    baselines = REPOSITORY / "baselines"

    def own_python(name: str, variable: str) -> List[str]:
        # An agent with an environment of its own: beside its harness, or where its variable says.
        folder = Path(os.environ.get(variable) or baselines / name)
        python = folder / ".venv" / "bin" / "python"
        if not python.is_file():
            raise ValueError(f"{name} is not installed in {_shown(str(folder))}: run baselines/{name}/install.sh "
                             f"(baselines/README.md)")
        return [str(python), str(baselines / name / "harness.py")]

    return {
        "openai-tools": lambda: [sys.executable, str(baselines / "openai-tools" / "harness.py")],
        "nanobot": lambda: own_python("nanobot", "PALE_NANOBOT"),
    }


BUNDLED = tuple(_bundled())  # `--agent <name>:<model>` for each


def expand(spec: str) -> str:
    """`<name>:<model>`, for a harness of baselines/, as the `exec:` it stands
    for; any other spec as it is. A harness that needs more than the model's
    name (its own options) is written out with `exec:`. Raises ValueError
    when the harness is not installed."""
    name, colon, model = spec.strip().partition(":")
    if name not in BUNDLED or not colon:
        return spec
    if not model.strip():
        raise ValueError(f"{name}: needs a model's name, as {name}:<model>")
    return EXEC + shlex.join([*_bundled()[name](), "--model", model.strip()])


def key_missing(spec: str) -> Optional[str]:
    """What to tell someone who named a harness of baselines/ and has not set
    the key it reads, or None. Said before a run starts: without it every
    turn would fail, one after the other, and the run would end ungraded."""
    name = spec.strip().partition(":")[0]
    if name in BUNDLED and not os.environ.get("OPENAI_API_KEY", "").strip():
        return (f"{name} reads its key from OPENAI_API_KEY, which is not set (and its server's address from "
                "OPENAI_BASE_URL, when the server is not OpenAI's). `pale-run run --help` lists what each agent reads")
    return None


def server_said(spec: str) -> Optional[str]:
    """For a harness of baselines/ named by name: the address its model is
    asked at, to print before a run. A key sent to the wrong server is the
    commonest slip (a relay's key without the relay's address), and it shows
    here before a turn fails. The key itself is never printed."""
    name = spec.strip().partition(":")[0]
    if name not in BUNDLED:
        return None
    address = os.environ.get("OPENAI_BASE_URL", "").strip()
    return (f"{name}: the model's server is {address} (OPENAI_BASE_URL)" if address
            else f"{name}: the model's server is OpenAI's own, since OPENAI_BASE_URL is not set")


def turn_request(view: View, result_chars: int = 6000) -> Dict[str, Any]:
    """The turn as the program reads it."""
    return {
        "schema": TURN_SCHEMA,
        "owner": view.owner,
        "session": view.session,
        "now": view.now,
        "user_present": view.user_present,
        "user_left": view.user_left,
        "write_fields": view.write_fields,
        # Each tool under the name the MCP server gives it, with the App's own name.
        # `notify_user` and `wait` are among them when they can be used.
        "mcp_server": SERVER,
        "tools": [{"name": mcp_name(tool["name"]), "tool": tool["name"], "app": tool.get("app"),
                   "description": tool.get("description", ""), "read_only": bool(tool.get("read_only")),
                   "inputSchema": tool.get("inputSchema") or {"type": "object", "properties": {}}}
                  for tool in view.tools],
        # Earlier conversations as the agent's memory gives them, and this one so far. With
        # the memory `own` there are none: remembering is the program's own to do.
        "memory": view.memory,
        "earlier": [{"session": past.get("session"), "at": past.get("at"),
                     "items": [_entry(item) for item in past.get("items", [])]} for past in view.earlier],
        "items": [_entry(item) for item in view.items],
        "prompt": reference_prompt(view, result_chars),
        # For a program that keeps the conversation itself: what is new since its last turn.
        "new": news(view),
    }


def _not_json(name: str) -> Any:
    raise ValueError(f"{name} is not JSON")


def read_result(out: str) -> Dict[str, Any]:
    """The last line of the output that is a turn result. Raises ValueError when there is none.
    Lines end at a newline only: JSON may hold other line separators (U+2028) unescaped. A line
    with NaN or Infinity is no result: Python reads them, and a record that held one would not
    be JSON to other readers."""
    for line in reversed(out.split("\n")):
        try:
            value = json.loads(line, parse_constant=_not_json)
        except ValueError:
            continue
        if isinstance(value, dict) and value.get("schema") == RESULT_SCHEMA:
            if not isinstance(value.get("text"), str):
                raise ValueError("the result has no 'text'")
            return value
    raise ValueError(f"no line of the output is a {RESULT_SCHEMA} object")


class CommandAgent(Agent):
    """An agent harness run as a program, once per turn."""

    def __init__(self, command: Sequence[str], timeout: float = 900.0, result_chars: int = 6000,
                 guard: Optional[Callable[[Any], bool]] = None) -> None:
        """`guard` tells whether a value holds something no record may keep
        (see agent.AccountGuard): a call that holds it does not reach an App,
        and the turn is stopped as a fault."""
        if not command:
            raise ValueError("exec: needs a command")
        # The program runs in an empty directory: a file named by a relative
        # path is named from where the runner was started.
        self.command = [_absolute(part) for part in command]
        self.guard = guard or (lambda value: False)
        # As the record names it, without the folders of the machine (_shown).
        self.name = EXEC + shlex.join(_shown(part) for part in self.command)
        self.timeout = timeout
        self.result_chars = result_chars
        self._state: Optional[Path] = None  # the program's folder for this run, made when first needed

    def _refused(self, value: Any) -> Optional[str]:
        """Why no record may keep `value`, or None."""
        return LEAK if self.guard(value) else KEY if holds_key(value) else None

    def turn(self, view: View, call: Call) -> str:
        self.usage = None
        request = turn_request(view, self.result_chars)
        sent = {**request["prompt"], "tools": view.tools}
        try:
            text, messages = self._run(view, call, request)
        except LLMError as exc:
            self.exchanged(**sent, error=f"{exc.__class__.__name__}: {exc}")
            raise
        why = self._refused(messages) if messages else None
        kept = {"messages_withheld": why} if why else {"messages": messages} if messages else {}
        self.exchanged(**sent, output=text, **kept)
        return text

    def _run(self, view: View, call: Call, request: Dict[str, Any]) -> tuple:
        result = self._start(request, view.tools, call)
        messages = result.get("messages") if isinstance(result.get("messages"), list) else []
        return result["text"].strip(), messages

    def _start(self, request: Dict[str, Any], tools: Sequence[Dict[str, Any]], call: Call) -> Dict[str, Any]:
        """Have the turn `request` taken once and return its result."""
        return self._accept(self._ask(request, tools, call))

    def _ask(self, request: Dict[str, Any], tools: Sequence[Dict[str, Any]], call: Call) -> Dict[str, Any]:
        """Start the program once with `request` and return the result it wrote."""
        if self._state is None:
            self._state = relay.state_folder()
        ended = run_with_tools(lambda config: self.command, json.dumps(request, ensure_ascii=False), tools,
                               call, self.timeout, guard=self._refused,
                               env={relay.STATE_ENV: str(self._state)}, name=f"'{_shown(self.command[0])}'")
        detail = relay.detail(ended, lambda text: self._refused(text) is not None)
        if ended.timed_out:
            raise LLMError("the harness did not finish the turn in time")
        if ended.returncode:
            raise LLMError(f"the harness exited with status {ended.returncode}: {detail}")
        try:
            return read_result(ended.out)
        except ValueError as exc:
            raise LLMError(f"the harness returned no result ({exc}): {detail}") from None

    def _accept(self, result: Dict[str, Any]) -> Dict[str, Any]:
        """Take what a result reports of the turn (what was used, who answered),
        and refuse one whose text no record may keep."""
        self.usage = _reported_usage(result.get("usage"))
        served = result.get("served") if isinstance(result.get("served"), dict) else {}
        if self._refused(served):
            served = {}  # what it says of itself is not worth a key in run.json
        for model in _names(served.get("models")):
            self.served.saw(model=model)
        self.served.used(_names(served.get("also_used")))
        self.served.saw(program=served.get("program"))
        if isinstance(served.get("effort"), str):
            self.served.effort = served["effort"]
        why = self._refused(result["text"])
        if why:
            raise relay.Withheld(why)
        return result

    def after_session(self, session: Dict[str, Any]) -> Dict[str, Any]:
        """Start the program once more for a conversation that has ended, with
        the conversation and no tools, so that it can write what it keeps of
        it. Returns what the start used and what the program's folder holds
        afterwards. Raises LLMError when the program failed."""
        request = {"schema": TURN_SCHEMA, "phase": AFTER_SESSION, "owner": session.get("owner"),
                   "session": session.get("session"), "now": session.get("at"), "user_present": False,
                   "mcp_server": SERVER, "tools": [], "memory": OWN, "earlier": [],
                   "items": [_entry(item) for item in session.get("items", [])]}
        try:
            self._start(request, [], lambda tool, arguments: dict(_OVER))
            return {"usage": self.usage, "state": state_files(self._state)}
        finally:
            self.usage = None  # it is not a turn's

    def finish(self, out_dir: Any) -> Optional[Dict[str, Any]]:
        """Put the program's folder into the record, when it holds anything,
        and remove it. Returns how many files were kept and which were not."""
        folder, self._state = self._state, None
        if folder is None:
            return None
        try:
            return keep_state(folder, Path(out_dir) / STATE_DIR)
        finally:
            shutil.rmtree(folder.parent, ignore_errors=True)  # the runner's folder around it (relay.state_folder)


def keys() -> List[str]:
    """The values of the environment's keys (see _SECRET_NAMES). One shorter
    than eight characters is no key: it would be found in ordinary text."""
    return [value for name, value in os.environ.items() if name.endswith(_SECRET_NAMES) and len(value) >= 8]


def holds_key(value: Any) -> bool:
    """Whether a text, or anything that can be written as JSON, holds the value of a key."""
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return any(key in text for key in keys())


def _open(path: Path) -> Any:
    """Open a file of the program's folder to read it: a regular file and
    nothing else. Never through a link, which could name a file the program
    cannot read itself, and never a pipe, which would keep the runner waiting."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise OSError(f"{path.name} is not a regular file")
    return os.fdopen(fd, "rb")


def _chunks(path: Path) -> Any:
    with _open(path) as source:
        yield from iter(lambda: source.read(_CHUNK), b"")


def state_files(folder: Optional[Path]) -> List[Dict[str, Any]]:
    """Every file of the program's folder: its path in it, its size and its
    SHA-256, read once, a piece at a time. A file that holds a key is marked
    (`holds_key`) and has no SHA-256 here: nothing made from a key is written
    down. A link is named with where it points and is not followed, a link to
    a folder included; a file or a link whose name holds a key is not listed,
    as its name cannot be written down."""
    out: List[Dict[str, Any]] = []
    if folder is None or folder.is_symlink() or not folder.is_dir():
        return out
    secrets = [key.encode("utf-8") for key in keys()]
    longest = max((len(secret) for secret in secrets), default=0)
    for base, folders, names in os.walk(folder):  # os.walk does not go into a folder that is a link
        for path in (Path(base) / name for name in folders + names):
            name, kind = path.relative_to(folder).as_posix(), os.lstat(path).st_mode
            if stat.S_ISLNK(kind):
                entry: Dict[str, Any] = {"path": name, "link": os.readlink(path)}
            elif stat.S_ISREG(kind):
                digest, size, tail, found = hashlib.sha256(), 0, b"", False
                for chunk in _chunks(path):
                    digest.update(chunk)
                    size += len(chunk)
                    # Also a key that lies across two pieces.
                    found = found or any(secret in tail + chunk for secret in secrets)
                    tail = chunk[-longest:] if longest else b""
                entry = {"path": name, "bytes": size, **({"holds_key": True} if found else {"sha256": digest.hexdigest()})}
            else:
                continue  # a folder, or a pipe or a socket the program left
            if not holds_key({key: entry.get(key) for key in ("path", "link")}):
                out.append(entry)
    return sorted(out, key=lambda entry: entry["path"])


def _copy(source: Path, copy: Path, sha256: str) -> bool:
    """Copy a file into the record, and say whether the copy is the file that
    was listed. One that changed since, under a program still at work, is not
    the file that was looked through for keys: the copy is removed."""
    copy.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    with open(copy, "wb") as written:
        for chunk in _chunks(source):
            digest.update(chunk)
            written.write(chunk)
    if digest.hexdigest() != sha256:
        copy.unlink()
        return False
    shutil.copystat(source, copy, follow_symlinks=False)
    return True


def keep_state(folder: Path, target: Path) -> Optional[Dict[str, Any]]:
    """Copy the files of the program's folder to `target` and say what was
    kept. Left out, and named: a file that holds a key, or that changed while
    it was being kept (`withheld`), and a file with which the copy would pass
    STATE_LIMIT (`too_large`). A link is counted (`links`) and not copied: in
    a record it would point at whatever is at that path where the record is
    read."""
    files = state_files(folder)
    if not files:
        return None
    kept, size, links = 0, 0, 0
    withheld: List[str] = []
    too_large: List[str] = []
    if target.is_symlink():
        target.unlink()  # what follows would be written where it points
    for entry in files:
        if "link" in entry:
            links += 1
        elif entry.get("holds_key"):
            withheld.append(entry["path"])
        elif size + entry["bytes"] > STATE_LIMIT:
            too_large.append(entry["path"])
        elif _copy(folder / entry["path"], target / entry["path"], entry["sha256"]):
            kept, size = kept + 1, size + entry["bytes"]
        else:
            withheld.append(entry["path"])
    return {"folder": STATE_DIR, "files": kept, "withheld": withheld,
            **({"links": links} if links else {}), **({"too_large": too_large} if too_large else {})}


def _reported_usage(value: Any) -> Optional[Dict[str, Any]]:
    """The numbers a harness reports for its turn that this runner knows (see USAGE_KEYS)."""
    if not isinstance(value, dict):
        return None
    out = {key: value[key] for key in REPORTED
           if isinstance(value.get(key), (int, float)) and not isinstance(value.get(key), bool)}
    return out or None


def _names(value: Any) -> List[str]:
    """Model names a harness reported: a list of them, or one name."""
    if isinstance(value, str):
        return [value]
    return [name for name in value if isinstance(name, str)] if isinstance(value, list) else []


def _absolute(part: str) -> str:
    """A relative path to an existing file, made absolute from the current
    directory; anything else as it is (a program found on PATH, a flag)."""
    return os.path.abspath(part) if not os.path.isabs(part) and os.path.isfile(part) else part


HOME = Path(os.path.realpath(os.path.expanduser("~")))


def _shown(part: str) -> str:
    """A path as a record shows it: inside the repository, from its root;
    elsewhere in the home folder, from `~`; so that a record does not carry
    the folders of the machine or the name of its user. The folder a path is
    in is resolved, its last part is not (a virtual environment's python is a
    link to elsewhere). An option's value (`--config=/path`) is shown alike."""
    if part.startswith("-") and "=" in part:
        flag, _, value = part.partition("=")
        return f"{flag}={_shown(value)}"
    if not os.path.isabs(part):
        return part
    path = os.path.normpath(part)
    path = Path(os.path.realpath(os.path.dirname(path))) / os.path.basename(path)
    for root, prefix in ((REPOSITORY, ""), (HOME, "~/")):
        try:
            return prefix + str(path.relative_to(root))
        except ValueError:
            continue
    return part


def shown_spec(spec: str) -> str:
    """An agent's spec as records and directory names show it: for `exec:`,
    the command as the agent names it (CommandAgent.name)."""
    if not spec.startswith(EXEC):
        return spec
    return EXEC + shlex.join(_shown(_absolute(part)) for part in parse_exec(spec))


def parse_exec(spec: str) -> List[str]:
    """The command of `exec:<command>`, split as a shell would split it."""
    return shlex.split(spec[len(EXEC):])
