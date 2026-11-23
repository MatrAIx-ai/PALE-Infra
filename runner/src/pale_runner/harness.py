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
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

from pale_user.llm import LLMError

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
    """The last line of the output that is a turn result. Raises ValueError when there is none."""
    for line in reversed(out.splitlines()):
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
        self.command = list(command)
        self.guard = guard or (lambda value: False)
        # As the record names it: a path inside this repository is written from
        # its root, so that a record does not carry the folders of the machine.
        self.name = EXEC + " ".join(_shown(part) for part in self.command)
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
                               name=f"'{self.command[0]}'")
        detail = (ended.err or ended.out).strip().replace("\n", " ")[-300:]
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
        for model in served.get("models") or ():
            self.served.saw(model=model)
        self.served.used(served.get("also_used") or ())
        self.served.saw(program=served.get("program"))
        if isinstance(served.get("effort"), str):
            self.served.effort = served["effort"]
        if self.guard(result["text"]):
            raise LLMError(LEAK)
        messages = result.get("messages") if isinstance(result.get("messages"), list) else []
        return result["text"].strip(), messages


def _reported_usage(value: Any) -> Optional[Dict[str, Any]]:
    """The numbers a harness reports for its turn that this runner knows (see USAGE_KEYS)."""
    if not isinstance(value, dict):
        return None
    out = {key: value[key] for key in REPORTED
           if isinstance(value.get(key), (int, float)) and not isinstance(value.get(key), bool)}
    return out or None


def _shown(part: str) -> str:
    """An absolute path inside the repository as written from its root, links
    not followed (a virtual environment's python is a link to elsewhere)."""
    if not os.path.isabs(part):
        return part
    try:
        return str(Path(os.path.normpath(part)).relative_to(REPOSITORY))
    except ValueError:
        return part


def shown_spec(spec: str) -> str:
    """An agent's spec as records and directory names show it: for `exec:`,
    with paths inside this repository written from its root."""
    if not spec.startswith(EXEC):
        return spec
    import shlex

    return EXEC + " ".join(_shown(part) for part in shlex.split(spec[len(EXEC):]))


def parse_exec(spec: str) -> List[str]:
    """The command of `exec:<command>`, split as a shell would split it."""
    import shlex

    return shlex.split(spec[len(EXEC):])
