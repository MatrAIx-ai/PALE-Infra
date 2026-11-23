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
"""

from __future__ import annotations

import json
import os
import shlex
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

from pale_user.llm import LLMError

from pale_runner import relay
from pale_runner.agent import _INTRO, USAGE_KEYS, Agent, Call, View, conversation, mechanics, presence
from pale_runner.relay import SERVER, mcp_name, run_with_tools

EXEC = "exec:"  # `--agent exec:<command>`
TURN_SCHEMA = "pale.turn/0.1"
RESULT_SCHEMA = "pale.turn-result/0.1"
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
        # Earlier conversations as the agent's memory gives them, and this one so far.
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
        ended = run_with_tools(lambda config: self.command, json.dumps(request, ensure_ascii=False), view.tools,
                               call, self.timeout, guard=lambda arguments: LEAK if self.guard(arguments) else None,
                               name=f"'{_shown(self.command[0])}'")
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
        messages = result.get("messages") if isinstance(result.get("messages"), list) else []
        return result["text"].strip(), messages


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
