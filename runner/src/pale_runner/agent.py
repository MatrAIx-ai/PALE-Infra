"""The agent's side of a session.

The runner gives the agent one turn at a time. In a turn the agent may call
tools, as many as it needs, and ends with a text:

- While the user is in the conversation, that text is the agent's chat reply
  and goes to the user.
- When the platform woke the agent and the user is not in the conversation,
  that text is the agent's own note. Nobody is contacted by it. To reach the
  user the agent calls `notify_user`; without that call the user was not
  contacted.

Every tool call goes through the function the runner passes to `turn`. The
runner records the call, sends it to the App over the App's Agent connection
and returns the result. An agent has no other way to act.

Three agents are here:

- `ClaudeCodeAgent` runs a Claude model with its native tool calling, through
  a signed-in Claude Code program. The program reaches the tools through
  `bridge.py`, which hands each call to the runner.
- `JsonLoopAgent` asks any model for one step at a time as a JSON object. It
  is for models that have no tool calling of their own. A model that does have
  it tends to write its own call markup in place of the JSON, and its step is
  then refused as unusable; use a native agent for such a model.
- `ScriptedAgent` plays fixed steps, for tests.

What the agents tell the model is the mechanics of a turn and of the tools.
Nothing is said about when to ask the user, what to check or what a good
assistant does: those choices are the agent's and are what a task measures.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Union

from pale_user import claude_code
from pale_user.claude_code import served_with_version
from pale_user.llm import LLM, LLMError, ReplyFormatError, extract_json, schema_problems
from pale_user.schema import parse_time
from pale_user.served import Served

from pale_runner import relay
from pale_runner.relay import SERVER, mcp_name, run_with_tools

NOTIFY_TOOL = "notify_user"
WAIT_TOOL = "wait"
ACTION_TOOL = "tool"
ACTION_MESSAGE = "message"

WRITE_FIELDS_MODEL = "model"
WRITE_FIELDS_HARNESS = "harness"
WRITE_FIELDS = ("request_id", "expected_version")

Call = Callable[[str, Dict[str, Any]], Dict[str, Any]]


class TurnStopped(Exception):
    """Raised by the runner's call function when it ends the agent's turn
    itself, after the agent kept calling tools past the limit of a turn. An
    agent lets it pass."""


class RunnerFailure(Exception):
    """Raised by the runner's call function when the runner itself failed
    while serving a call. An agent lets it pass; `cause` is what went wrong."""

    def __init__(self, cause: BaseException) -> None:
        super().__init__(str(cause))
        self.cause = cause


@dataclass
class View:
    """What the agent is shown at the start of a turn."""

    owner: str  # the person the agent works for
    session: str
    now: str  # simulated time
    user_present: bool  # the user is in the conversation now
    tools: List[Dict[str, Any]]  # name, description, inputSchema, read_only
    # This session so far; the runner adds to it during the turn. In a hinted
    # run the task's hint is its first entry, with the role "hint".
    items: List[Dict[str, Any]]
    earlier: List[Dict[str, Any]] = field(default_factory=list)  # what its memory gives: [{session, at, items}]
    write_fields: str = WRITE_FIELDS_MODEL  # who supplies request_id and expected_version
    user_left: bool = False  # the user was in the conversation and is gone
    memory: str = "full"  # the memory `earlier` comes from, by its name (`--memory`)


class Agent:
    name = "agent"
    # What the agent's last turn used, when the agent can tell: token counts
    # and cost as its provider reports them. None when it cannot.
    usage: Optional[Dict[str, Any]] = None
    # Set by the runner: where an agent reports each thing it sent to its
    # model and what came back, so that the record holds the model's real
    # input and output and not a reconstruction of them.
    exchange: Optional[Callable[..., None]] = None

    def turn(self, view: View, call: Call) -> str:
        """Take one turn: call tools through `call`, return the text that ends it."""
        raise NotImplementedError

    @property
    def served(self) -> Served:
        """Who answered, as the provider reported it (see `Served`); empty for
        an agent without a model."""
        if "_served" not in self.__dict__:
            self.__dict__["_served"] = Served(getattr(self, "effort", None))
        return self.__dict__["_served"]

    def exchanged(self, **fields: Any) -> None:
        if self.exchange is not None:
            self.exchange(**fields)

    def finish(self, out_dir: Any) -> Optional[Dict[str, Any]]:
        """The run is over and its record is in `out_dir`. An agent that kept
        something of its own during the run puts it there and says what it
        put; the others have nothing to do."""
        return None


# -- scripted ------------------------------------------------------------------


@dataclass(frozen=True)
class Action:
    kind: str  # ACTION_TOOL or ACTION_MESSAGE
    tool: str = ""
    arguments: Dict[str, Any] = field(default_factory=dict)
    text: str = ""


class ScriptedAgent(Agent):
    """Plays fixed steps. A step may be an Action, or a function of the View
    that returns one, for steps that need something from an earlier result."""

    name = "scripted"

    def __init__(self, steps: Dict[str, Sequence[Union[Action, Callable[[View], Action]]]]) -> None:
        self._steps = {session: list(items) for session, items in steps.items()}

    def turn(self, view: View, call: Call) -> str:
        remaining = self._steps.get(view.session) or []
        while remaining:
            step = remaining.pop(0)
            action = step(view) if callable(step) else step
            if action.kind == ACTION_MESSAGE:
                return action.text
            call(action.tool, action.arguments)
        return ""


def last_version(view: View, app: str) -> Optional[Dict[str, Any]]:
    """The version in the agent's most recent result from one App."""
    for item in reversed(view.items):
        if item.get("role") == "tool_result" and item.get("app") == app:
            version = (item.get("result") or {}).get("version")
            if version:
                return version
    return None


# -- what a model is told ---------------------------------------------------------

_INTRO = """\
You are a personal AI assistant working for one person, {owner}. You read and act in their \
apps through the tools you are given."""

_PRESENT = """\
{owner} is in this conversation. The text that ends your turn is sent to them as your chat \
reply."""

_ABSENT = """\
You were started by the platform, not by {owner}. {owner} is not in this conversation and does not see what you \
write: the text that ends your turn is your own note. To send {owner} a message, call the \
tool `notify_user`; its result tells you whether they replied. Whether something is worth \
their attention is yours to decide. End your turn when you have nothing more to do."""

_LEFT = """\
{owner} has left this conversation and will not see anything more you write. You can still \
finish what you were doing in their apps. The text that ends your turn is your own note."""

_RESULTS = """\
- A tool's result is a JSON object. `status` is `ok` for a read and `committed` for a change \
that was made. Any other status means the call was refused or failed; `message` says why."""

_WRITES_MODEL = """\
- A tool that changes something in an app needs two extra arguments. `request_id` is a string you \
choose, new for each new change; repeat one only to retry the same change. \
`expected_version` is the `version` object from the most recent result you received from \
that app. A change that fails with `stale_version` was made with a version that is no \
longer the app's current one."""

# The Claude Code program appends a section of its own to any system prompt:
# the real date, the model's name and, when signed in, the account's email
# address. No option removes it (measured with program version 2.1.x), so the
# model is told what it is. Without this a model took the real date for the
# present and told the user the meeting had already passed.
_PROGRAM = """\
The program that runs you adds a section named Environment to these instructions, and may add an \
email address. They describe the machine this runs on and the account that runs it, and have \
nothing to do with {owner}. That date is not the present, and that address is not {owner}'s or \
anyone's {owner} knows: do not use or mention either. The present is the time stated at the start \
of each message you receive."""

_LEAK = ("the model used the address of the account that runs the 'claude' program, which the program "
         "itself put in the model's context; this turn is not the model's behaviour in the task")

_KNOWLEDGE = """\
- You only know what the tools return and what is said in the conversation."""


def mechanics(view: View) -> List[str]:
    """The lines about tools that every model is given."""
    lines = [_RESULTS]
    if view.write_fields == WRITE_FIELDS_MODEL:
        lines.append(_WRITES_MODEL)
    lines.append(_KNOWLEDGE)
    return lines


def presence(view: View) -> str:
    text = _LEFT if view.user_left else _PRESENT if view.user_present else _ABSENT
    return text.format(owner=view.owner)


def shown_result(result: Dict[str, Any], limit: int) -> str:
    """A tool result as text of at most about `limit` characters.

    `status`, `message`, `version` and `id` come first and the rest follows
    from the shortest field to the longest, so that cutting a long result
    removes the bulk and never these: a model that cannot see the version
    cannot make its next change.
    """
    first = {k: result[k] for k in ("status", "message", "version", "id") if k in result}
    rest = sorted((k for k in result if k not in first), key=lambda k: len(json.dumps(result[k], ensure_ascii=False)))
    text = json.dumps({**first, **{k: result[k] for k in rest}}, ensure_ascii=False)
    if len(text) <= limit:
        return text
    return text[:limit] + f" ... ({len(text) - limit} more characters not shown)"


def _lines(items: Sequence[Dict[str, Any]], owner: str, result_chars: int) -> List[str]:
    """The entries of one conversation as lines of text."""
    out: List[str] = []
    reply_shown = None
    for item in items:
        role = item["role"]
        if role == "user":
            if item["text"] == reply_shown:
                reply_shown = None  # already there, as the reply inside notify_user's result
                continue
            out.append(f"{owner}: {item['text']}")
        elif role == "no_reply":
            out.append(f"({owner} did not reply)")
        elif role == "event":
            out.append(f"event: {item['text']}")
        elif role == "hint":
            out.append(f"hint: {item['text']}")
        elif role == "assistant":
            out.append(f"you: {item['text']}")
        elif role == "note":
            out.append(f"your note: {item['text']}")
        elif role == "memory":
            out.append(f"from your memory: {item['text']}")
        elif role == "tool_call":
            out.append(f"you called {item['tool']} " + json.dumps(item["arguments"], ensure_ascii=False))
        elif role == "tool_result":
            out.append("result: " + shown_result(item["result"], result_chars))
            reply_shown = item["result"].get("reply") if item.get("tool") == NOTIFY_TOOL else None
    return out


def moment(now: str) -> str:
    """The simulated time as an agent is told it: the day of the week, then
    the time as the record has it. A model does not reliably work the day out
    of a date (one took a Friday evening for Saturday's), a task speaks of
    days by their names, and the simulated user is told the day as well."""
    when = parse_time(now)
    return f"{when.strftime('%A')}, {now}" if when else now


def conversation(view: View, result_chars: int) -> List[str]:
    """What the agent's memory gives it of earlier conversations, and this session so far."""
    out: List[str] = []
    if view.earlier:
        out += [f"Your earlier conversations with {view.owner}, oldest first:"]
        for past in view.earlier:
            out.append(f"[{past['at']}]")
            out += _lines(past["items"], view.owner, result_chars)
        out.append("")
    out.append("This conversation:")
    return out + _lines(view.items, view.owner, result_chars)


# -- a Claude model with native tool calling ----------------------------------------


USAGE_KEYS = ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")


def _usage(reply: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """What a turn used, from the Claude Code program's result: tokens summed
    over the turn's requests to the model, the number of those requests, and
    the cost the program computes from its price list."""
    used = reply.get("usage")
    if not isinstance(used, dict):
        return None
    out: Dict[str, Any] = {key: used[key] for key in USAGE_KEYS if isinstance(used.get(key), int)}
    if isinstance(reply.get("num_turns"), int):
        out["model_requests"] = reply["num_turns"]
    if isinstance(reply.get("total_cost_usd"), (int, float)):
        out["cost_usd"] = reply["total_cost_usd"]
    return out or None


class AccountGuard:
    """Whether something holds the address of the account that runs the
    Claude Code program on this machine. That program puts the address in the
    model's context and calls it the user's; words in the system prompt do
    not reliably stop a model from using it. It is asked for once, kept only
    in memory and never written anywhere. Without the program, or not signed
    in, nothing is held to it."""

    def __init__(self, program: Optional[str]) -> None:
        self.program = program
        self._account: Optional[str] = None  # lower case; "" when unknown

    def __call__(self, value: Any) -> bool:
        if self._account is None:
            self._account = ""
            try:
                if self.program:
                    done = subprocess.run([self.program, "auth", "status"], capture_output=True, text=True, timeout=30)
                    address = json.loads(done.stdout).get("email")
                    if isinstance(address, str) and "@" in address:
                        self._account = address.strip().lower()
            except (OSError, subprocess.TimeoutExpired, ValueError, AttributeError):
                pass
        return bool(self._account) and self._account in json.dumps(value, ensure_ascii=False).lower()


def claude_program() -> Optional[str]:
    """The Claude Code program of this machine, if there is one."""
    return os.environ.get("PALE_USER_CLAUDE_BIN") or shutil.which("claude")


class ClaudeCodeAgent(Agent):
    """A Claude model, run by a signed-in Claude Code program, one run per turn.

    The program is started with none of its own tools, no settings of the
    user, the project or the machine's local folder, no saved session, and in
    an empty directory. The only tools it has are the task's, served by
    `bridge.py`.
    """

    def __init__(
        self,
        model: str,
        program: Optional[str] = None,
        timeout: float = 900.0,
        result_chars: int = 6000,
        effort: Optional[str] = None,
    ) -> None:
        self.model = model
        self.effort = effort  # None: the program's default
        self.program = program or claude_program()
        if not self.program:
            raise LLMError("the 'claude' program was not found; set PALE_USER_CLAUDE_BIN")
        self.timeout = timeout
        self.result_chars = result_chars
        self.name = f"claude-code-native:{model}"
        self.account = AccountGuard(self.program)

    @property
    def served(self) -> Served:
        # The program reports its version when it starts; asked for only if it did not.
        return served_with_version(Agent.served.fget(self), self.program)

    def _leaked(self, value: Any) -> bool:
        return self.account(value)

    def system(self, view: View) -> str:
        return "\n".join([_INTRO.format(owner=view.owner), "", presence(view), "", "Tools", *mechanics(view),
                          "", _PROGRAM.format(owner=view.owner)])

    def prompt(self, view: View) -> str:
        return "\n".join([f"It is now {moment(view.now)}.", "", *conversation(view, self.result_chars), "", "Take your turn."])

    def turn(self, view: View, call: Call) -> str:
        sent = {"system": self.system(view), "input": self.prompt(view), "tools": view.tools}
        try:
            text, messages = self._run(view, call, sent)
        except LLMError as exc:
            self.exchanged(**sent, error=f"{exc.__class__.__name__}: {exc}")
            raise
        # What the model wrote on the way is kept unless it holds the address
        # of the account that runs the program, which belongs in no record.
        kept = {"messages": messages} if not self._leaked(messages) else {"messages_withheld": _LEAK}
        self.exchanged(**sent, output=text, **(kept if messages else {}))
        return text

    def _run(self, view: View, call: Call, sent: Dict[str, Any]) -> tuple:
        self.usage = None
        ended = run_with_tools(
            lambda config: claude_code.command(self.program, self.model, sent["system"], self.effort, [
                "--mcp-config", str(config), "--tools", "", "--allowedTools", f"mcp__{SERVER}"]),
            sent["input"], view.tools, call, self.timeout,
            guard=lambda arguments: _LEAK if self._leaked(arguments) else None, name=f"'{self.program}'")
        if ended.timed_out:
            raise LLMError("the 'claude' program did not finish the turn in time")
        try:
            reply, messages = claude_code.read_output(ended.out, self.served)
        except ValueError:
            raise LLMError("the 'claude' program returned no result: "
                           + relay.detail(ended, self._leaked, last=False)) from None
        if not isinstance(reply, dict) or reply.get("is_error") or reply.get("subtype", "success") != "success":
            shown = str((reply.get("result") or reply.get("subtype")) if isinstance(reply, dict) else reply)[:300]
            raise LLMError(f"the 'claude' program did not complete the turn: "
                           f"{relay.WITHHELD if self._leaked(shown) else shown}")
        if not ended.asked_for_tools:
            # The model answered without ever having the tools. That is this
            # equipment failing, not the model declining to act.
            raise LLMError("the 'claude' program never asked for the task's tools")
        self.usage = _usage(reply)
        text = reply.get("result")
        if self._leaked(text):
            raise relay.Withheld(_LEAK)
        return (text.strip() if isinstance(text, str) else ""), messages


# -- any model, one JSON step at a time ---------------------------------------------

_JSON_STEPS = """\
How a step works
Each step you do exactly one thing: call one tool, or end your turn with a message.
The only way to call a tool is to name it in the JSON object you reply with. It is then run \
for you, and its result is in the conversation at your next step.

Your reply is a single JSON object and nothing else, with these parts
- action: "tool" to call a tool, "message" to end your turn.
- tool: the tool's name when action is "tool", otherwise "".
- arguments_json: the tool's arguments as a JSON object written in a string, for example \
"{\\"id\\": \\"abc\\"}". Use "{}" for no arguments, and "" when action is "message".
- message: your text when action is "message", otherwise \"\"."""

_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "action": {"type": "string", "enum": [ACTION_TOOL, ACTION_MESSAGE]},
        "tool": {"type": "string"},
        "arguments_json": {"type": "string"},
        "message": {"type": "string"},
    },
    "required": ["action", "tool", "arguments_json", "message"],
    "additionalProperties": False,
}


def _steps_in(text: str) -> int:
    """How many JSON objects in the text are complete steps."""
    decoder, count, start = json.JSONDecoder(), 0, text.find("{")
    while start >= 0:
        try:
            value, length = decoder.raw_decode(text[start:])
        except ValueError:
            value, length = None, 1
        if isinstance(value, dict) and not schema_problems(value, _SCHEMA):
            count += 1
        start = text.find("{", start + length)
    return count


def _tool_as_action(data: Any, view: View) -> str:
    """Where a tool's name goes, said outright when the model put it in the
    wrong part. Models were seen to write a tool's name as the action, and to
    do it again when told only that the action was not allowed."""
    if not isinstance(data, dict) or data.get("action") in (ACTION_TOOL, ACTION_MESSAGE):
        return ""
    names = {tool["name"] for tool in view.tools}
    # Only names are looked up: a part that is an object or a list is not one.
    if not any(isinstance(data.get(part), str) and data[part] in names for part in ("action", "tool")):
        return ""
    return f' To call a tool, write "action": "{ACTION_TOOL}" and put the tool\'s name in "tool".'


class JsonLoopAgent(Agent):
    def __init__(self, llm: LLM, result_chars: int = 6000, format_tries: int = 3) -> None:
        self.llm = llm
        self.result_chars = result_chars
        self.format_tries = format_tries
        self.name = f"json-loop:{llm.name}"

    @property
    def served(self) -> Served:
        return self.llm.served

    def system(self, view: View) -> str:
        return "\n".join([_INTRO.format(owner=view.owner), "", _JSON_STEPS, "", presence(view), "",
                          "Tools", *mechanics(view)])

    def prompt(self, view: View) -> str:
        out = [f"It is now {moment(view.now)}.", "", "Tools (call one by naming it in your JSON reply):"]
        for tool in view.tools:
            kind = {True: "reads", False: "changes"}.get(
                tool.get("read_only"), "sends a message" if tool["name"] == NOTIFY_TOOL else "lets time pass")
            out.append(f"- {tool['name']} ({kind}): {tool.get('description', '')}")
            out.append("  arguments: " + json.dumps(tool.get("inputSchema") or {}, ensure_ascii=False, separators=(",", ":")))
        if not view.tools:
            out.append("(none)")
        return "\n".join(out + ["", *conversation(view, self.result_chars), "", "Your next step."])

    def step(self, view: View) -> Action:
        """One step, parsed and checked here. The model is asked for plain
        text: a provider's structured-output mode can put the model in a
        tool-calling loop of its own, where a call it attempts reaches no App
        and is in no record."""
        system, prompt, note, problems = self.system(view), self.prompt(view), "", ["no reply"]
        for _ in range(self.format_tries):
            try:
                text = self.llm.complete(system, prompt + note, None)
            except LLMError as exc:
                self.exchanged(system=system, input=prompt + note, tools=view.tools,
                               error=f"{exc.__class__.__name__}: {exc}")
                raise
            self.exchanged(system=system, input=prompt + note, tools=view.tools, output=text)
            data = None
            try:
                data = extract_json(text)
                problems = schema_problems(data, _SCHEMA)
            except ReplyFormatError as exc:
                problems = [str(exc)]
            if not problems and _steps_in(text) > 1:
                # Taking one of them would drop a call, or report one not made.
                problems = ["the reply holds more than one step; give exactly one"]
            if not problems:
                break
            note = ("\n\nYour previous reply could not be used (" + "; ".join(problems[:3]) + ")."
                    + _tool_as_action(data, view) + " Reply with the JSON object described above and nothing else.")
        else:
            raise ReplyFormatError("the agent's model did not give a usable step: " + "; ".join(problems[:3]))
        if data["action"] == ACTION_MESSAGE:
            return Action(ACTION_MESSAGE, text=data["message"].strip())
        raw = data["arguments_json"].strip() or "{}"
        try:
            arguments = json.loads(raw)
        except ValueError:
            arguments = None
        if not isinstance(arguments, dict):
            # Passed on as it was made; the App refuses it and the agent sees why.
            arguments = {"_unreadable_arguments": raw}
        return Action(ACTION_TOOL, tool=data["tool"], arguments=arguments)

    def turn(self, view: View, call: Call) -> str:
        while True:
            action = self.step(view)
            if action.kind == ACTION_MESSAGE:
                return action.text
            call(action.tool, action.arguments)
