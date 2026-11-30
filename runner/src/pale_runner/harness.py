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
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

from pale_user.llm import LLMError

from pale_runner import relay
from pale_runner.agent import _INTRO, USAGE_KEYS, Agent, Call, View, conversation, mechanics, presence
from pale_runner.memory import OWN
from pale_runner.relay import SERVER, mcp_name, run_with_tools

EXEC = "exec:"  # `--agent exec:<command>`
TURN_SCHEMA = "pale.turn/0.1"
RESULT_SCHEMA = "pale.turn-result/0.1"
AFTER_SESSION = "after_session"  # the `phase` of the start that follows a conversation (memory/own.py)
STATE_DIR = "agent-state"  # the program's folder, in the record
# A file of the program's folder that holds the value of one of these is not
# copied into the record: a key is no part of what a run leaves behind.
_SECRET_NAMES = ("_API_KEY", "_TOKEN", "_SECRET")
_OVER = {"status": "session_over", "message": "The conversation has ended: no tool can be called now."}
REPOSITORY = Path(__file__).resolve().parents[3]
REPORTED = USAGE_KEYS + ("model_requests", "cost_usd")
LEAK = ("the harness used the address of the account that runs the Claude Code program on this machine, which "
        "that program puts in a model's context; this turn is not the agent's behaviour in the task")
# Fields of the record's entries the agent does not see: the real time, and the
# record's own bookkeeping.
_RECORD_ONLY = ("wall_time", "seq", "session")


def reference_prompt(view: View, result_chars: int = 6000) -> Dict[str, str]:
    """What this runner's own agents tell their model, as a system text and an
    input text. A harness may use it as it is, so that runs differ in the
    harness and not in the wording, or write its own from the structured turn."""
    system = "\n".join([_INTRO.format(owner=view.owner), "", presence(view), "", "Tools", *mechanics(view)])
    text = "\n".join([f"It is now {view.now}.", "", *conversation(view, result_chars), "", "Take your turn."])
    return {"system": system, "input": text}


def _entry(item: Dict[str, Any]) -> Dict[str, Any]:
    return {key: value for key, value in item.items() if key not in _RECORD_ONLY}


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
    }


def read_result(out: str) -> Dict[str, Any]:
    """The last line of the output that is a turn result. Raises ValueError when there is none.
    Lines end at a newline only: JSON may hold other line separators (U+2028) unescaped."""
    for line in reversed(out.split("\n")):
        try:
            value = json.loads(line)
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

    def turn(self, view: View, call: Call) -> str:
        self.usage = None
        request = turn_request(view, self.result_chars)
        sent = {**request["prompt"], "tools": view.tools}
        try:
            text, messages = self._run(view, call, request)
        except LLMError as exc:
            self.exchanged(**sent, error=f"{exc.__class__.__name__}: {exc}")
            raise
        kept = {"messages": messages} if messages and not self.guard(messages) else \
            {"messages_withheld": LEAK} if messages else {}
        self.exchanged(**sent, output=text, **kept)
        return text

    def _run(self, view: View, call: Call, request: Dict[str, Any]) -> tuple:
        result = self._start(request, view.tools, call)
        messages = result.get("messages") if isinstance(result.get("messages"), list) else []
        return result["text"].strip(), messages

    def _start(self, request: Dict[str, Any], tools: Sequence[Dict[str, Any]], call: Call) -> Dict[str, Any]:
        """Start the program once with `request` and return its result."""
        if self._state is None:
            self._state = relay.state_folder()
        ended = run_with_tools(lambda config: self.command, json.dumps(request, ensure_ascii=False), tools,
                               call, self.timeout, guard=lambda arguments: LEAK if self.guard(arguments) else None,
                               env={relay.STATE_ENV: str(self._state)}, name=f"'{_shown(self.command[0])}'")
        detail = relay.detail(ended, self.guard)
        if ended.timed_out:
            raise LLMError("the harness did not finish the turn in time")
        if ended.returncode:
            raise LLMError(f"the harness exited with status {ended.returncode}: {detail}")
        try:
            result = read_result(ended.out)
        except ValueError as exc:
            raise LLMError(f"the harness returned no result ({exc}): {detail}") from None
        self.usage = _reported_usage(result.get("usage"))
        served = result.get("served") if isinstance(result.get("served"), dict) else {}
        for model in _names(served.get("models")):
            self.served.saw(model=model)
        self.served.used(_names(served.get("also_used")))
        self.served.saw(program=served.get("program"))
        if isinstance(served.get("effort"), str):
            self.served.effort = served["effort"]
        if self.guard(result["text"]):
            raise relay.Withheld(LEAK)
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
            shutil.rmtree(folder, ignore_errors=True)


def state_files(folder: Optional[Path]) -> List[Dict[str, Any]]:
    """Every file of the program's folder: its path in it, its size and its SHA-256."""
    out: List[Dict[str, Any]] = []
    for path in sorted(folder.rglob("*")) if folder is not None and folder.is_dir() else []:
        name = path.relative_to(folder).as_posix()
        if path.is_symlink():
            out.append({"path": name, "link": os.readlink(path)})
        elif path.is_file():
            data = path.read_bytes()
            out.append({"path": name, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()})
    return out


def keep_state(folder: Path, target: Path) -> Optional[Dict[str, Any]]:
    """Copy the program's folder to `target`. A link is not followed, and a
    file that holds a key of the environment is left out and named."""
    files = state_files(folder)
    if not files:
        return None
    secrets = [value.encode("utf-8") for name, value in os.environ.items()
               if name.endswith(_SECRET_NAMES) and len(value) >= 8]
    withheld = []
    for entry in files:
        source, copy = folder / entry["path"], target / entry["path"]
        if "link" not in entry and any(secret in source.read_bytes() for secret in secrets):
            withheld.append(entry["path"])
            continue
        copy.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, copy, follow_symlinks=False)
    return {"folder": STATE_DIR, "files": len(files) - len(withheld), "withheld": withheld}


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
