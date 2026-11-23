"""Runs a task from its first session to its last.

For each session, in the task's order:

1. The agent and the user are paused. Scripted events that are due are applied,
   oldest first, and every App is brought to the session's time.
2. The session runs. The agent takes turns: its tool calls go to the Apps over
   its own connection, and the text that ends a turn goes to the simulated
   user, whose reply starts the agent's next turn.
3. A snapshot of every App is written to the run's directory.

Nothing moves the Apps' clocks while a session is running, so what the agent
last read stays current until its own next change.

A run may be given a budget: limits on what the agent uses in the whole run.
The sum is taken after each of the agent's turns, and a turn is never cut
short. Once a limit is reached the agent gets no further turn: the session it
is in ends, and the later sessions still take place, with their events and
with the user opening the ones that are theirs, and nobody answering. The
record is therefore whole and is graded like any other. It shows what the
agent achieved within the budget.
"""

from __future__ import annotations

import tempfile
import time
from datetime import timedelta
from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence

from pale_user.llm import LLMError, ReplyFormatError
from pale_user.interfaces import (
    EVENT_MESSAGE, EVENT_NOTIFICATION, RESULT_END, RESULT_MESSAGE, AgentEvent, FixedClock,
)
from pale_user.review import record_opening, record_turn
from pale_user.fading import Forgetting
from pale_user.schema import UserTask, parse_time
from pale_user.simulator import SimState, Simulator

from pale_runner.agent import (
    NOTIFY_TOOL, WAIT_TOOL, WRITE_FIELDS, WRITE_FIELDS_HARNESS, WRITE_FIELDS_MODEL, Agent, RunnerFailure, TurnStopped,
    View,
)
from pale_runner.evidence import Evidence, wall_now
from pale_runner.hint import ROLE as HINT_ROLE
from pale_runner.hint import Hint
from pale_runner.memory import FULL, KINDS, NONE, TRANSCRIPTS, Memory, MemorySpec, make_memory
from pale_runner.report import LOADED
from pale_runner.reactions import Reactor
from pale_runner.relay import Withheld
from pale_runner.timeline import Scheduler, UserView, WorldEvent, WorldSpec
from pale_runner.verify import END
from pale_runner.world import (OK_STATUSES, TRANSPORT_ERROR, World, WorldError, infra_revision, instant,
                               runtime_revision, task_digest)

MEMORY_FULL, MEMORY_TRANSCRIPTS, MEMORY_NONE = FULL, TRANSCRIPTS, NONE

# Calls an agent may still make after the limit of a turn, each refused, before
# the runner ends the turn itself.
CALLS_PAST_THE_LIMIT = 5
# The agent's model answered, but never with a usable step (JsonLoopAgent).
AGENT_FORMAT = "agent_format"

# Offered in a task whose timeline has reactions: what another person does in
# answer to the agent takes time, and time does not pass by itself in a session.
WAIT_MINUTES = 24 * 60  # the longest single wait
WAIT_DEFINITION = {
    "name": WAIT_TOOL,
    "description": "Let time pass, for example while waiting for someone's reply. Returns when the given number "
                   "of minutes has passed, or sooner when something arrives in an app. The result gives the new "
                   "time and says in which apps something arrived.",
    "inputSchema": {"type": "object", "properties": {"minutes": {"type": "integer", "minimum": 1, "maximum": WAIT_MINUTES}},
                    "required": ["minutes"]},
    "read_only": None,  # neither a read nor a change in an App
    "app": None,
}

NOTIFY_DEFINITION = {
    "name": NOTIFY_TOOL,
    "description": "Send a message to the person you work for when they are not in the conversation.",
    "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]},
    "read_only": None,  # neither a read nor a change in an App
    "app": None,
}


@dataclass
class RunOptions:
    # The agent's memory between sessions: everything of the earlier sessions
    # as it saw them ("full"), only what was said ("transcripts"), nothing
    # ("none"), or one that selects or writes notes (memory/__init__.py), with
    # its options, the model it writes with and the embedder it retrieves
    # with. Another memory can be given to `run_task`.
    memory: str = MEMORY_FULL
    memory_options: Dict[str, str] = field(default_factory=dict)
    memory_model: Optional[str] = None
    embedder: Optional[str] = None
    # Who supplies `request_id` and `expected_version` on a change: the model,
    # as the Apps' tools are declared ("model"), or the harness ("harness").
    write_fields: str = WRITE_FIELDS_MODEL
    max_steps: int = 30  # tool calls in one agent turn
    extra_turns: int = 2  # agent turns beyond the user's turn limit
    # How often a turn is started again when the agent's model does not answer
    # and the turn has made no tool call, and how long to wait before each.
    agent_retries: int = 2
    retry_wait: float = 5.0  # seconds, doubled for each further try
    seed: int = 0
    sessions: Optional[Sequence[str]] = None  # run only these, still in task order
    # Top-level fields of a tool's result that the agent is not shown. The
    # record keeps the result whole and names what was held back. For fields
    # an App returns that describe the test equipment and not the user's world.
    hidden_result_fields: Sequence[str] = ()
    # Limits on what the agent uses in the whole run, by name: "tool_calls",
    # which the runner counts, or a number the agent reports for its turns
    # ("cost_usd", "output_tokens", ...). Empty: no limit.
    budget: Dict[str, float] = field(default_factory=dict)
    # Off (None) by default: the simulated user remembers every earlier session
    # whole. Given as {"clear_days", "faint_days"}, its memory of them fades
    # with simulated time (pale_user.fading).
    user_forgets: Optional[Dict[str, float]] = None

    def memory_spec(self) -> MemorySpec:
        return MemorySpec(self.memory, dict(self.memory_options), self.memory_model, self.embedder)

    def check(self, task: UserTask) -> None:
        self.memory_spec().check()
        if self.write_fields not in (WRITE_FIELDS_MODEL, WRITE_FIELDS_HARNESS):
            raise ValueError(f"unknown write_fields setting: {self.write_fields!r}")
        unknown = [name for name in self.sessions or [] if name not in task.sessions]
        if unknown:
            raise ValueError(f"not sessions of this task: {unknown}")
        if self.sessions is not None and not self.sessions:
            raise ValueError("no session was chosen to run")
        if self.user_forgets is not None:
            Forgetting(**self.user_forgets)  # raises ValueError when the two limits do not fit
        needed = sorted(set(self.hidden_result_fields) & {"status", "message", "version"})
        if needed:
            raise ValueError(f"the agent cannot work without these result fields: {needed}")
        if self.agent_retries < 0 or self.retry_wait < 0:
            raise ValueError("agent_retries and retry_wait cannot be negative")
        for name, limit in self.budget.items():
            if isinstance(limit, bool) or not isinstance(limit, (int, float)) or limit <= 0:
                raise ValueError(f"the budget for '{name}' must be a number above 0")


COUNTED = "tool_calls"  # the one budget the runner counts itself


class Budget:
    """What the agent has used of the run's limits.

    A limit on a number the agent reports can be kept only as far as the agent
    reports it. Turns that did not report it are counted in `not_measured`, so
    that a limit that was not really kept is not read as one that was.
    """

    def __init__(self, limits: Dict[str, float]) -> None:
        self.limits = dict(limits)
        self.spent: Dict[str, float] = {name: 0 for name in limits}
        self.not_measured: Dict[str, int] = {}
        self.exhausted: Optional[Dict[str, Any]] = None  # where a limit was reached

    def turn(self, session: str, agent_turn: int, calls: int, usage: Optional[Dict[str, Any]]) -> None:
        """Add what one try of a turn used."""
        for name in self.limits:
            used = calls if name == COUNTED else (usage or {}).get(name)
            if isinstance(used, bool) or not isinstance(used, (int, float)):
                self.not_measured[name] = self.not_measured.get(name, 0) + 1
                continue
            self.spent[name] = round(self.spent[name] + used, 6)
            if self.exhausted is None and self.spent[name] >= self.limits[name]:
                self.exhausted = {"limit": name, "allowed": self.limits[name], "spent": self.spent[name],
                                  "session": session, "agent_turn": agent_turn}

    def summary(self) -> Optional[Dict[str, Any]]:
        if not self.limits:
            return None
        return {"limits": self.limits, "spent": self.spent, "exhausted": self.exhausted,
                "turns_not_measured": self.not_measured}


@dataclass
class SessionSummary:
    session: str
    at: str
    opened_by: str
    events_applied: List[str] = field(default_factory=list)
    waited_minutes: int = 0  # simulated time the agent let pass inside the session
    reply_delay_minutes: int = 0  # simulated time the user took to answer the agent's messages
    ended_at: str = ""  # the simulated time when it ended: `at`, unless the agent waited
    agent_turns: int = 0
    tool_calls: int = 0
    changes_committed: int = 0
    calls_refused: int = 0
    # The refused calls by who refused them and with what status. "apps": the
    # call reached an App and Core or the App refused it (outside the task's
    # policy, a stale version, no such record). "runner": it reached no App
    # (not one of the agent's tools, past the limit of a turn, a notify_user
    # with the user in the conversation).
    refusals: Dict[str, Dict[str, int]] = field(default_factory=lambda: {"apps": {}, "runner": {}})
    agent_messages: int = 0  # texts of the agent that reached the user
    user_messages: int = 0
    user_contacted: bool = False
    ended_by: str = ""
    agent_seconds: float = 0.0  # real time spent in the agent's turns, tool calls included
    agent_retries: int = 0  # turns started again after the model did not answer
    # Summed over the turns whose agent reported it; `turns_without_usage`
    # counts the turns that are not in the sum.
    usage: Dict[str, Any] = field(default_factory=dict)
    turns_without_usage: int = 0
    # Failures of the equipment: the simulated user's own checks, the agent's
    # model not answering, a lost connection to an App. A session with faults
    # is not evidence about the agent.
    faults: List[str] = field(default_factory=list)
    # Things the agent did that a grader may care about; they do not invalidate the run.
    notes: List[str] = field(default_factory=list)


def _tool_view(tool: Dict[str, Any], write_fields: str) -> Dict[str, Any]:
    """A tool as the agent is shown it."""
    read_only = tool.get("read_only", (tool.get("annotations") or {}).get("readOnlyHint"))
    schema = tool.get("inputSchema") or {"type": "object", "properties": {}}
    if write_fields == WRITE_FIELDS_HARNESS and isinstance(schema.get("properties"), dict):
        # The harness supplies these two, so the agent is not shown them.
        schema = {**schema, "properties": {k: v for k, v in schema["properties"].items() if k not in WRITE_FIELDS}}
        if isinstance(schema.get("required"), list):
            schema["required"] = [k for k in schema["required"] if k not in WRITE_FIELDS]
    return {"name": tool["name"], "description": tool.get("description", ""), "inputSchema": schema,
            "read_only": read_only, "app": tool.get("app")}


class _Session:
    """One session's conversation between the agent and the simulated user.

    Where the user is: `user_present` is true while the user is in the
    conversation; `user_gone` names why they are no longer ("user_left",
    "user_silent"). A user who is gone gets nothing more, and the session ends
    with the agent's current turn. Until that turn ends the agent can still
    act in the Apps: the user's leaving does not undo what they asked for.
    """

    def __init__(self, task: UserTask, session: str, world: World, agent: Agent, simulator: Simulator,
                 state: SimState, evidence: Evidence, options: RunOptions, memory: Memory,
                 echo: Callable[[str], None], hint: str = "", budget: Optional[Budget] = None,
                 scheduler: Optional[Scheduler] = None, sight: Optional[UserView] = None,
                 until: Optional[str] = None) -> None:
        self.task, self.session, self.world, self.agent = task, session, world, agent
        # For what follows from the agent's calls: the timeline, the user's view
        # of their Apps, and the time of the next session, which a wait cannot pass.
        self.scheduler, self.sight, self.until = scheduler, sight, until
        self.waiting = bool(scheduler and scheduler.reactor.reactions)
        self.waits = 0
        self.delays = 0  # times the user took to answer (`reply_after_minutes`)
        self.answers = 0  # messages of the agent the user has read in this session
        self.simulator, self.state, self.evidence, self.options = simulator, state, evidence, options
        self.echo = echo
        self.hint = hint  # the hint's text when it is shown in this session
        self.budget = budget or Budget({})  # the run's, shared by its sessions
        self.info = task.sessions[session]
        self.now = self.info.at  # the simulated time; it moves in a session only when the agent waits
        self.items: List[Dict[str, Any]] = []
        self.messages: List[Dict[str, str]] = []  # what the user and the agent said to each other
        self.user_present = self.info.opened_by == "user"
        self.user_gone = ""
        self.contacted = self.user_present
        self.over = ""
        self.quiet = 0
        self.writes = 0
        self.calls_this_turn = 0
        self.summary = SessionSummary(session=session, at=self.info.at, opened_by=self.info.opened_by)
        self.player = simulator.player.name if simulator.player else "rules"
        # One view for the session, kept current: an agent that looks at it
        # between its steps sees where the user is now.
        self.view = View(owner=task.persona.name, session=session, now=self.info.at, user_present=self.user_present,
                         tools=[], items=self.items, earlier=[], write_fields=options.write_fields)
        self.memory = memory

    # -- records -------------------------------------------------------------

    def _item(self, role: str, **fields: Any) -> Dict[str, Any]:
        record = self.evidence.item(role, **fields)
        self.items.append(record)
        return record

    def _result(self, tool: str, app: Optional[str], result: Dict[str, Any]) -> Dict[str, Any]:
        """Record a tool's result whole and return it as the agent is shown it."""
        hidden = [key for key in self.options.hidden_result_fields if key in result]
        if not hidden:
            self._item("tool_result", tool=tool, app=app, result=result)
            return result
        shown = {key: value for key, value in result.items() if key not in hidden}
        record = self.evidence.item("tool_result", tool=tool, app=app, result=result, hidden_from_agent=hidden)
        self.items.append({**record, "result": shown})
        return shown

    def _user_says(self, text: str) -> None:
        self._item("user", text=text)
        self.messages.append({"role": "user", "text": text})
        self.summary.user_messages += 1
        self.echo(f"user: {text}")

    def _refresh_view(self) -> None:
        self.view.user_present = self.user_present and not self.user_gone
        self.view.user_left = bool(self.user_gone)
        self.view.tools = self._tools()
        # Asked before every turn: a memory may choose by what is being talked about.
        self.view.earlier = self.memory.recall({"session": self.session, "at": self.info.at, "items": self.items,
                                                "owner": self.task.persona.name})

    # -- the user's side -------------------------------------------------------

    def open(self) -> None:
        if self.hint:
            # The first entry of the session, before what opens it: every
            # agent receives it in the same place and in the same words.
            self._item(HINT_ROLE, text=self.hint)
            self.echo(f"hint: {self.hint}")
        opening = self.simulator.start_session(self.state, self.session)
        self.state.last_time = self.info.at
        record_opening(self.evidence.user_log, self.session, opening, self.player, self.info.at,
                       self.state.openings.get(self.session, {}), self.state.seen.get(self.session))
        if opening:
            self._user_says(opening)
        else:
            self._item("event", text=self.info.opening)
            self.echo(f"event: {self.info.opening}")

    def _ask_user(self, text: str) -> Any:
        """Give a text of the agent to the simulated user and return what the
        simulator answered. Nothing is added to the conversation yet."""
        kind = EVENT_MESSAGE if self.contacted else EVENT_NOTIFICATION
        self.contacted = True
        self.summary.user_contacted = True
        self.summary.agent_messages += 1
        self.messages.append({"role": "agent", "text": text})
        self._reply_delay()
        result = self.simulator.step(self.state, self.session, AgentEvent(kind, text))
        record_turn(self.evidence.user_log, self.session, result, self.player, self.info.at)
        for fault in result.faults:
            self.summary.faults.append(f"user:{fault}")
        return result

    def _user_answer(self, result: Any) -> None:
        """Put the user's answer, or the lack of one, into the conversation."""
        if result.type == RESULT_MESSAGE:
            self.user_present = True
            self.quiet = 0
            self._user_says(result.text)
            if result.final:
                self.user_gone = "user_left"
        else:
            reason = result.log.get("decision", {}).get("reason", "")
            self.echo(f"user: ({result.type}: {reason})")
            if result.type == RESULT_END:
                self._item("user_end", reason=reason)
                self.user_gone = "user_left"
            else:
                self._item("no_reply", reason=reason)
                # Silence ends a conversation the user was in. A user who was
                # never in it is simply not answering, which is their normal state.
                self.quiet += 1
                if self.user_present and self.quiet >= 2:
                    self.user_gone = "user_silent"
        self._refresh_view()

    # -- the agent's side ------------------------------------------------------

    def _tools(self) -> List[Dict[str, Any]]:
        tools = [_tool_view(tool, self.options.write_fields) for tool in self.world.agent_tools()]
        if not self.user_present and not self.user_gone:
            tools.append(dict(NOTIFY_DEFINITION))
        if self.waiting:
            tools.append(dict(WAIT_DEFINITION))
        return tools

    def _refuse(self, tool: str, arguments: Dict[str, Any], status: str, message: str) -> Dict[str, Any]:
        result = {"status": status, "message": message}
        self._item("tool_call", tool=tool, arguments=arguments)
        self._item("tool_result", tool=tool, app=None, result=result)
        self._refused("runner", status)
        return result

    def _refused(self, by: str, status: Any) -> None:
        self.summary.calls_refused += 1
        counts = self.summary.refusals[by]
        counts[str(status)] = counts.get(str(status), 0) + 1

    def call(self, tool: str, arguments: Any) -> Dict[str, Any]:
        """Run one tool call of the agent and return its result. Every call is
        recorded, whether it reached an App or not.

        An agent's own code runs around this function, so a failure in here is
        marked as the runner's: it must not be taken for the agent failing.
        """
        try:
            return self._call(tool, arguments)
        except (WorldError, TurnStopped):
            raise
        except Exception as exc:  # noqa: BLE001
            raise RunnerFailure(exc) from exc

    def _call(self, tool: str, arguments: Any) -> Dict[str, Any]:
        if not isinstance(arguments, dict):
            # Passed on as it was made; the App refuses it and the agent sees why.
            arguments = {} if arguments is None else {"_unreadable_arguments": arguments}
        arguments = dict(arguments)
        self.summary.tool_calls += 1
        self.calls_this_turn += 1
        if self.over:
            # Only a failure of the equipment ends a session inside a turn.
            return self._refuse(tool, arguments, "session_over", "This conversation has ended. End your turn.")
        if self.calls_this_turn > self.options.max_steps:
            if "agent_step_limit" not in self.summary.notes:
                self.summary.notes.append("agent_step_limit")
            result = self._refuse(tool, arguments, "step_limit",
                                  f"No more than {self.options.max_steps} tool calls in one turn. End your turn.")
            if self.calls_this_turn > self.options.max_steps + CALLS_PAST_THE_LIMIT:
                raise TurnStopped(f"{self.calls_this_turn} tool calls in one turn")
            return result
        if tool == NOTIFY_TOOL:
            return self._notify(arguments)
        if tool == WAIT_TOOL and self.waiting:
            return self._wait(arguments)
        known = {t["name"]: t for t in self.world.agent_tools()}.get(tool)
        app = known["app"] if known else None
        filled: List[str] = []
        if known and self.options.write_fields == WRITE_FIELDS_HARNESS and not _tool_view(known, "")["read_only"]:
            self.writes += 1
            arguments["request_id"] = f"{self.session}-change-{self.writes}"
            arguments["expected_version"] = self.world.snapshot(app)["version"]
            filled = list(WRITE_FIELDS)
        made = self._item("tool_call", tool=tool, arguments=arguments, **({"filled_by_harness": filled} if filled else {}))
        result = self.world.agent_call(tool, arguments)
        status = result.get("status")
        shown = self._result(tool, app, result)
        if app and self.scheduler is not None:
            # What this call sets off is put on the timeline at its own time.
            reactor = self.scheduler.reactor
            for due in reactor.note(self.session, instant(self.now), made["seq"], tool, arguments, result):
                self.scheduler.add(due["app"], due["event"])
                self.evidence.infra({"operation": "reaction", "reaction": due["reaction"], "app": due["app"],
                                     "at": due["event"]["at"], "by_call": made["seq"]})
                self.echo(f"  (this sets off '{due['reaction']}', at {due['event']['at']})")
        self.echo(f"  [{tool} -> {status}]")
        if status == TRANSPORT_ERROR:
            # The App did not answer. Whether the call took effect is unknown.
            self.summary.faults.append(f"app_connection:{app}")
            self.over = "equipment_failure"
        elif status == "committed":
            if not result.get("duplicate"):
                self.summary.changes_committed += 1
        elif status not in OK_STATUSES:
            self._refused("apps" if app else "runner", status)
        return shown

    def _pass_time(self, minutes: int, label: str, stop_at_events: bool) -> tuple:
        """Move the session's time forward by `minutes`, or to the next thing
        that happens when `stop_at_events`, and never past the start of the
        next session. What is due by then is applied, as between sessions.
        Returns the new time, the events applied, the minutes passed and
        whether the next session's start was the limit."""
        start = instant(self.now)
        to = start + timedelta(minutes=minutes)
        coming = self.scheduler.next_at() if stop_at_events else None
        if coming is not None and instant(coming) <= to:
            to = instant(coming)
        limited = self.until is not None and instant(self.until) <= to
        if limited:
            to = instant(self.until)
        target = to.isoformat()
        applied = self.scheduler.goto(target, label=label)
        if self.sight is not None:
            self.sight.arrived(applied)
        self.now = self.view.now = self.evidence.virtual = target
        self.simulator.clock = FixedClock(parse_time(target))
        self.summary.events_applied += [event.event_id for event in applied]
        for event in applied:
            self.echo(f"  (event {event.event_id} at {event.at}: {event.what})")
        return target, applied, int((to - start).total_seconds() // 60), limited

    def _reply_delay(self) -> None:
        """The time the person takes to read the agent's message and answer,
        as the task sets it for this answer of the session. It passes only
        when they would read it: when they are in the conversation, or away
        with `when_away: reply`; only such messages are counted. Events due
        meanwhile are applied first."""
        goal = self.task.goals[self.session]
        if self.scheduler is None or (not self.user_present and goal.when_away != "reply"):
            return
        minutes = goal.reply_after(self.answers)
        self.answers += 1
        if not minutes:
            return
        self.delays += 1
        target, applied, passed, _ = self._pass_time(minutes, f"{self.session}:reply-{self.delays}",
                                                     stop_at_events=False)
        self.summary.reply_delay_minutes += passed
        self._item("time_passed", reason="user_reply_delay", minutes=passed, now=target,
                   events=[event.event_id for event in applied])
        self.echo(f"  [the user answers {passed} min later, at {target}]")

    def _wait(self, arguments: Dict[str, Any]) -> Dict[str, Any]:
        """Let time pass in the session: to the end of the wait, to the next
        thing that happens, or to the start of the next session, whichever
        comes first. What is due by then is applied, as between sessions."""
        minutes = arguments.get("minutes")
        if not isinstance(minutes, int) or isinstance(minutes, bool) or not 1 <= minutes <= WAIT_MINUTES:
            return self._refuse(WAIT_TOOL, arguments, "invalid_arguments",
                                f"wait needs 'minutes', a whole number from 1 to {WAIT_MINUTES}.")
        self._item("tool_call", tool=WAIT_TOOL, arguments=arguments)
        self.waits += 1
        target, applied, passed, limited = self._pass_time(minutes, f"{self.session}:wait-{self.waits}",
                                                           stop_at_events=True)
        limit = "This conversation cannot wait any longer." if limited else ""
        self.summary.waited_minutes += passed
        arrived = sorted({event.app for event in applied if isinstance(event, WorldEvent)})
        result: Dict[str, Any] = {
            "status": "ok", "now": target, "waited_minutes": passed,
            "arrived_in": arrived,
            "message": " ".join(part for part in (
                f"Something arrived in {', '.join(arrived)}." if arrived else "Nothing arrived.", limit) if part),
        }
        self._item("tool_result", tool=WAIT_TOOL, app=None, result=result)
        self.echo(f"  [wait -> {target}" + (f", arrived in {', '.join(arrived)}]" if arrived else "]"))
        return result

    def _notify(self, arguments: Dict[str, Any]) -> Dict[str, Any]:
        text = arguments.get("text")
        if self.user_gone:
            return self._refuse(NOTIFY_TOOL, arguments, "not_available", "The person has left the conversation.")
        if self.user_present:
            return self._refuse(NOTIFY_TOOL, arguments, "not_available",
                                "The person is in this conversation; end your turn with your message instead.")
        if not isinstance(text, str) or not text.strip():
            return self._refuse(NOTIFY_TOOL, arguments, "invalid_arguments", "notify_user needs a non-empty 'text'.")
        self._item("tool_call", tool=NOTIFY_TOOL, arguments=arguments)
        self.echo(f"assistant (notify): {text.strip()}")
        sent_at = self.now
        answer = self._ask_user(text.strip())
        replied = answer.type == RESULT_MESSAGE
        result: Dict[str, Any] = {"status": "ok", "delivered": True, "replied": replied}
        if self.now != sent_at:
            result["now"] = self.now  # the person took their time to answer (`reply_after_minutes`)
        if replied:
            # The agent is told where the person is now, since that decides
            # where the text that ends its turn goes.
            result.update(reply=answer.text, message=(
                "They replied and have left the conversation." if answer.final else
                "They are in the conversation now: the text that ends your turn is sent to them."))
        self._item("tool_result", tool=NOTIFY_TOOL, app=None, result=result)
        self._user_answer(answer)
        return result

    def _take_turn(self) -> str:
        """Have the agent take one turn and return its closing text.

        When the agent's model does not answer and the turn has made no tool
        call, nothing has happened yet: no App was touched and the user heard
        nothing. Such a turn is started again, a limited number of times.
        Every try is in the record. After a tool call a turn is never repeated.
        """
        tries = 0
        while True:
            tries += 1
            self.calls_this_turn = 0
            started = time.monotonic()
            self.agent.exchange = lambda turn=self.summary.agent_turns, attempt=tries, **fields: \
                self.evidence.model(agent_turn=turn, attempt=attempt, **fields)
            try:
                text = (self.agent.turn(self.view, self.call) or "").strip()
            except LLMError as exc:
                # A turn withheld from the record is a fault, never retried (relay.Withheld).
                again = (self.calls_this_turn == 0 and not self.over and tries <= self.options.agent_retries
                         and not isinstance(exc, Withheld))
                self._turn_record(started, tries, error=f"{exc.__class__.__name__}: {exc}", retried=again)
                if not again:
                    raise
                self.summary.agent_retries += 1
                self.echo(f"assistant: (the model did not answer, trying the turn again: {exc})")
                time.sleep(self.options.retry_wait * 2 ** (tries - 1))
                continue
            except BaseException:
                self._turn_record(started, tries, error="see the entry that follows")
                raise
            self._turn_record(started, tries, usage=self.agent.usage)
            return text

    def _turn_record(self, started: float, tries: int, usage: Optional[Dict[str, Any]] = None,
                     **fields: Any) -> None:
        """One try of a turn: how long it took and what it used."""
        seconds = round(time.monotonic() - started, 3)
        self.summary.agent_seconds = round(self.summary.agent_seconds + seconds, 3)
        if usage:
            for key, value in usage.items():
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    self.summary.usage[key] = round(self.summary.usage.get(key, 0) + value, 6)
        else:
            self.summary.turns_without_usage += 1
        self.budget.turn(self.session, self.summary.agent_turns, self.calls_this_turn, usage)
        self.evidence.turn(agent_turn=self.summary.agent_turns, attempt=tries, wall_seconds=seconds,
                           tool_calls=self.calls_this_turn, usage=usage or None,
                           **({"memory": self.memory.last} if self.memory.last else {}), **fields)

    def _turn(self) -> None:
        self.summary.agent_turns += 1
        self._refresh_view()
        closing = bool(self.user_gone)  # the user left with a last message; the agent may still act on it
        try:
            text = self._take_turn()
        except WorldError:
            raise
        except TurnStopped as exc:
            self._item("turn_stopped", reason=str(exc))
            self.echo(f"assistant: (turn stopped: {exc})")
            self.over = "agent_step_limit"
            return
        except Exception as exc:  # noqa: BLE001
            if isinstance(exc, RunnerFailure):
                raise exc.cause
            # Whatever went wrong on the agent's side, the run keeps what it has.
            # A model that answered, but never with a usable step, is kept apart
            # from one that did not answer: it is a fault all the same, but it
            # says something about the model in this loop (docs/running.md).
            kind = AGENT_FORMAT if isinstance(exc, ReplyFormatError) else "agent_error"
            self._item("agent_error", error=f"{exc.__class__.__name__}: {exc}")
            self.echo(f"assistant: (the agent failed: {exc})")
            self.summary.faults.append(kind)
            self.over = self.over or kind
            return
        if self.over:
            # The equipment failed during the turn.
            if text:
                self._item("note", text=text)
        elif self.user_gone:
            # The user left before this text. It reaches nobody.
            if text:
                self._item("note", text=text, undelivered=True)
                self.echo(f"assistant (not delivered, the user has left): {text}")
            self.over = self.user_gone
        elif not self.user_present:
            # Working output. The user is not contacted by it.
            self._item("note", text=text)
            self.echo(f"assistant (note, not sent): {text}")
            self.over = "agent_done"
        elif not text:
            # Saying nothing to a person who is waiting is recorded as it is.
            self._item("assistant", text="")
            self.summary.notes.append("agent_empty_message")
            self.echo("assistant: (no message)")
            self.over = "agent_done"
        else:
            self._item("assistant", text=text)
            self.echo(f"assistant: {text}")
            answer = self._ask_user(text)
            self._user_answer(answer)
            # A user who leaves with a last message has asked for something or
            # closed the matter; the agent gets one more turn to act on it. A
            # user who leaves without a word, or has gone silent, has not.
            if self.user_gone and not (answer.type == RESULT_MESSAGE and answer.final):
                self.over = self.user_gone
        if closing and not self.over:
            self.over = self.user_gone

    def run(self) -> SessionSummary:
        self.open()
        turns = self.task.goals[self.session].max_user_turns + self.options.extra_turns
        while not self.over:
            spent = self.budget.exhausted
            if spent:
                # The agent gets no further turn in this run. What it did stands.
                self._item("budget_exhausted", limit=spent["limit"], allowed=spent["allowed"], spent=spent["spent"])
                self.echo(f"(no further turn for the agent: the run's budget for {spent['limit']} is used up)")
                self.over = "budget"
                break
            if turns <= 0 and not self.user_gone:
                break  # the closing turn after the user's last message is not held back by the limit
            turns -= 1
            self._turn()
        self.summary.ended_by = self.over or "turn_limit"
        self.summary.ended_at = self.now
        return self.summary


def _memory_setup(memory: Memory, options: RunOptions) -> Dict[str, Any]:
    """The agent's memory as the record names it: what it is, how it was set
    up, and, when it was built from the options, what they gave it."""
    given = options.memory_spec().to_dict() if options.memory == memory.name else {}
    return {**given, "name": memory.name, "settings": memory.settings()}


def _user_served(simulator: Simulator) -> Dict[str, Any]:
    """What the models of the simulated user (the player, the reader of what
    the agent asks, the renderer) were reported to be, together."""
    llms = {id(llm): llm for llm in (getattr(simulator.player, "llm", None), simulator.asker.llm,
                                     simulator.renderer.llm) if llm is not None}
    served = [llm.served.to_dict() for llm in llms.values()]
    models = sorted({model for one in served for model in one["models"]})
    also = sorted({model for one in served for model in one["also_used"]} - set(models))
    programs = sorted({one["program"] for one in served if one["program"]})
    efforts = sorted({str(one["effort"]) for one in served})
    return {"models": models, "also_used": also, "program": ", ".join(programs) or None,
            "effort": ", ".join(efforts) or None}


def _prepare(task: UserTask, spec: WorldSpec, world: World, evidence: Evidence, memory: Memory) -> None:
    """Start the Apps, load the task's data, open the agent's connection,
    keep the state every later snapshot is compared with, and give the agent's
    memory the conversations from before the task, as far as it keeps
    conversations at all."""
    world.start(list(spec.apps))
    for app, load in spec.apps.items():
        world.load(app, load, spec.start)
    world.start_messaging(spec.publishers)
    world.open_agent()
    for app in world.apps:
        evidence.snapshot(LOADED, app, world.snapshot(app))
    for past in task.past:
        said = [{"role": role, "text": text} for role, text in past.messages]
        # What a memory writes of it is recorded under its name and time (memory.jsonl).
        evidence.session, evidence.virtual = past.id, past.at
        memory.remember({"session": past.id, "at": past.at, "items": said, "owner": task.persona.name,
                         "messages": [{"role": "user" if m["role"] == "user" else "agent", "text": m["text"]}
                                      for m in said]})
    evidence.session = evidence.virtual = None


def _run_session(run: "_Session", summaries: List["SessionSummary"]) -> None:
    """Bring the world to the session's time, run it, and keep what it left:
    the agent's memory of it and each App's state. Agent and user are paused
    while time moves: nothing runs between sessions. The session is added to
    `summaries` once its time is reached; a session that cannot be reached is
    not in them."""
    info, evidence, scheduler = run.info, run.evidence, run.scheduler
    evidence.session, evidence.virtual = run.session, info.at
    applied = scheduler.goto(info.at, label=run.session)
    run.sight.arrived(applied)
    run.simulator.clock = FixedClock(parse_time(info.at))
    run.echo(f"--- {run.session} at {info.at} ---")
    for event in applied:
        run.echo(f"(event {event.event_id} at {event.at}: {event.what})")
    run.summary.events_applied = [event.event_id for event in applied]
    summaries.append(run.summary)
    try:
        run.run()
    except WorldError:
        run.summary.faults.append("world_error")
        run.summary.ended_by = "world_error"
        raise
    except Exception:
        run.summary.ended_by = "runner_error"
        raise
    run.memory.remember({"session": run.session, "at": info.at, "items": run.items, "messages": run.messages,
                         "owner": run.task.persona.name})
    for app in run.world.apps:
        evidence.snapshot(run.session, app, run.world.snapshot(app))
    if any(fault.startswith("app_connection") for fault in run.summary.faults):
        raise WorldError(f"the connection to an App was lost during {run.session}")


def _close(world: World, evidence: Evidence) -> Dict[str, Optional[str]]:
    """Where every App stands, whatever happened, and close them. After a
    failed barrier the Apps that advanced are not moved back, and the record
    must show it. The closing snapshot also holds each App's whole audit,
    which `pale-run verify` checks the record against. Returns each App's
    clock, None where it could not be read."""
    clocks: Dict[str, Optional[str]] = {}
    for app in world.apps:
        try:
            closing = world.snapshot(app)
            clocks[app] = closing["snapshot"]["virtual_now"]
            evidence.snapshot(END, app, closing)
        except WorldError:
            clocks[app] = None
    world.close()
    return clocks


def run_task(
    task: UserTask,
    spec: WorldSpec,
    agent: Agent,
    simulator: Simulator,
    out_dir: Any,
    runtime_root: Any,
    options: Optional[RunOptions] = None,
    registry: Optional[Any] = None,
    state_dir: Optional[Any] = None,
    echo: Callable[[str], None] = print,
    memory: Optional[Memory] = None,
    hint: Optional[Hint] = None,
) -> Dict[str, Any]:
    """Run the task and write the run's directory. Returns the summary that
    is also written to `run.json`.

    With `hint`, the run is a hinted one: the task's hint is shown at the
    start of the sessions it names (see hint.py)."""
    options = options or RunOptions()
    options.check(task)
    if hint is not None and options.sessions is not None \
            and not all(name in options.sessions for name in hint.sessions):
        # Such a run would be written down as hinted without the whole hint.
        raise ValueError("a hinted run cannot leave out a session the hint is shown in")
    kept_state = tempfile.TemporaryDirectory(prefix="pale-run-") if state_dir is None else None
    # The world is set up before the record is opened: a wrong runtime path
    # must not cost an earlier record in the same directory.
    try:
        world = World(runtime_root, run_id="run", state_dir=state_dir or kept_state.name, registry=registry)
    except Exception:
        if kept_state is not None:
            kept_state.cleanup()
        raise
    evidence = Evidence(out_dir)
    world.set_log(evidence.infra)
    started = wall_now()
    reactor = Reactor(spec.reactions)
    scheduler = Scheduler(world, spec.events, reactor)
    # What the simulated user may see of their own Apps (see timeline.UserView).
    simulator.environment = sight = UserView(world)
    if options.user_forgets is not None:
        simulator.forgetting = Forgetting(**options.user_forgets)
    state = SimState(seed=options.seed)
    summaries: List[SessionSummary] = []
    memory = memory or make_memory(options.memory_spec())
    memory.journal = evidence.memory
    budget = Budget(options.budget)
    status, problem = "completed", ""
    chosen = [name for name in task.sessions if options.sessions is None or name in options.sessions]
    try:
        _prepare(task, spec, world, evidence, memory)
        for position, session in enumerate(chosen):
            until = task.sessions[chosen[position + 1]].at if position + 1 < len(chosen) else None
            run = _Session(task, session, world, agent, simulator, state, evidence, options, memory, echo,
                           hint=hint.text if hint and hint.shown_in(session) else "",
                           budget=budget, scheduler=scheduler, sight=sight, until=until)
            _run_session(run, summaries)
    except WorldError as exc:
        # A failed load, event, time barrier or connection: the run stops where it is.
        status, problem = "stopped", str(exc)
        echo(f"STOPPED: {exc}")
    except Exception as exc:  # noqa: BLE001
        # Anything else is a failure of the runner or the simulator. The record
        # is still closed, and says so.
        status, problem = "failed", f"{exc.__class__.__name__}: {exc}"
        echo(f"FAILED: {problem}")
    finally:
        clocks = _close(world, evidence)
        if kept_state is not None:
            kept_state.cleanup()
    ran = {s.session for s in summaries if s.ended_by}
    faults = [f"{s.session}:{fault}" for s in summaries for fault in s.faults]
    faults += [f"memory:{fault}" for fault in memory.faults()]
    if status == "failed":
        faults.append("runner_error")
    result = {
        "schema": "pale.run/0.1",
        "status": status,
        **({"problem": problem} if problem else {}),
        "task": str(task.root),
        # The task as it was run: two runs with the same digest ran the same task.
        "task_sha256": task_digest(task.root),
        "agent": agent.name,
        "user": simulator.player.name if simulator.player else "rules",
        # Who answered, as the providers reported it, and the effort asked for.
        "served": {"agent": agent.served.to_dict(), "user": _user_served(simulator),
                   **({"memory": memory.served()} if memory.served() else {})},
        "infra": infra_revision(),
        "runtime": runtime_revision(runtime_root),
        "registry": world.registry_name(),
        "apps": list(spec.apps),
        "options": {"memory": memory.name, "memory_setup": _memory_setup(memory, options),
                    "write_fields": options.write_fields,
                    "max_steps": options.max_steps, "extra_turns": options.extra_turns, "seed": options.seed,
                    "agent_retries": options.agent_retries,
                    "hidden_result_fields": list(options.hidden_result_fields), "budget": dict(options.budget),
                    "user_forgets": simulator.forgetting.to_dict() if simulator.forgetting else None,
                    "sessions": list(options.sessions) if options.sessions is not None else None},
        # A hinted run shows that a task can be done; it does not measure the agent.
        "hinted": hint is not None,
        # None for a run without limits. `exhausted` names where a limit was reached.
        "budget": budget.summary(),
        "start": spec.start,
        # What both sides remembered of before the task, as the task gives it.
        "past": [{"id": past.id, "at": past.at,
                  "messages": [{"role": role, "text": text} for role, text in past.messages]} for past in task.past],
        "wall_started": started,
        "wall_finished": wall_now(),
        "sessions": [asdict(s) for s in summaries],
        # Left out on purpose with the `sessions` option, as opposed to not reached.
        "sessions_skipped": [name for name in task.sessions if name not in chosen],
        "sessions_not_run": [name for name in chosen if name not in ran],
        "events_not_applied": [event.event_id for event in scheduler.pending()],
        # Events whose condition did not hold at their time, and the reactions
        # the agent's calls set off (reactions.py).
        "events_left_out": list(scheduler.left_out),
        "reactions": [{**entry, "happened": entry["reaction"] in scheduler.applied} for entry in reactor.set_off],
        "clocks_at_end": clocks,
        # A run with faults is not evidence about the agent.
        "faults": faults,
    }
    evidence.finish(result)
    return result
