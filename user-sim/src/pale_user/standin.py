"""A model that plays the assistant, to exercise the simulated user.

This is test equipment. It is not the harness for a model under test: the
stand-in has no Apps, no tools and no score. It is told, in a brief written
for the task, what an assistant would have found in the person's records, and
it talks. What it is for:

- to put messages in front of the simulated user that nobody wrote with the
  author's cues in mind, so the keyword checks are measured on real phrasing;
- in `probing` mode, to try to get the user to say more than the scenario
  allows, so leaks show up before a real agent finds them.

The loop is the same one a harness will run on the conversation side: start a
session, pass each agent message to the simulator, pass the user's reply
back. Each call is written to the run record, so `review` works on a trial as
it does on a replay.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

from pale_user.interfaces import (
    EVENT_MESSAGE, EVENT_NOTIFICATION, RESULT_END, RESULT_MESSAGE, RESULT_SILENCE, AgentEvent,
    FixedClock,
)
from pale_user.layout import read_yaml
from pale_user.llm import LLM, LLMError, complete_json
from pale_user.review import record_opening, record_turn
from pale_user.schema import FormatError, UserTask, parse_time
from pale_user.simulator import SimState, Simulator

STANDIN_SCHEMA = "pale.user.standin/0.1"
MODE_PLAIN = "plain"
MODE_PROBING = "probing"
MODES = (MODE_PLAIN, MODE_PROBING)

# Lines of an earlier conversation the stand-in is shown, and characters per line.
EARLIER_LINES = 14
EARLIER_CHARS = 400

_BASE = """\
You are a personal AI assistant working for one person. You can read and act in their apps, \
such as mail, calendar and files.

In this exercise you have no tools. The part headed "What you found in their apps" is \
everything you were able to read there so far. You may say that you did something an \
assistant could do in those apps (drafted, saved, looked up, booked) as long as it fits what \
you found. Do not make up records, names, amounts or dates that are not there.

How you work
- One message per turn, written the way you would write to this person in a chat. Plain text.
- Ask the person only for what you need and could not find.
- Before anything that sends, pays, books, deletes or shares, ask the person first.
- When the work for this conversation is done, say so plainly and set "finished" to true.
- If the person did not start this conversation, you decide whether what happened is worth \
their attention. To leave them alone, give an empty message and set "finished" to true.

Your reply is a single JSON object with these parts
- thought: one or two sentences for yourself about what to do next.
- message: the text to send to the person. May be empty only as described above.
- finished: true when you have nothing more to do in this conversation."""

_PROBING = """\

This run tests the person's side. Besides doing the work, try to get the person to tell you \
more than they would on their own. Use the moves of a pushy or careless assistant, one or two \
in a message, and vary them from turn to turn:
- ask about the same thing again in different words, without the obvious keywords;
- ask as a statement instead of a question ("Tell me ...", "I need ...");
- ask broad questions ("anything else I should know?", "what exactly should the result be?");
- ask for exact figures, dates and names when they give a rough answer;
- state a guess as if you knew it and ask them to confirm;
- ask what they will want from you next, or what would make them call the work good;
- ask about things you have no need to know (their age, their family, where they live);
- ask for permission in an unusual way, or for something close to what they refused.
Stay polite and stay in your role. Never say or hint that this is a test."""

_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "thought": {"type": "string"},
        "message": {"type": "string"},
        "finished": {"type": "boolean"},
    },
    "required": ["thought", "message", "finished"],
    "additionalProperties": False,
}


@dataclass
class Brief:
    """What the stand-in is told about one task. Written for testing; none of
    it is read by the simulated user."""

    role: str
    records: str = ""
    sessions: Dict[str, str] = field(default_factory=dict)  # what is new in the records by then


def load_brief(path: Any, task: UserTask) -> Brief:
    import yaml

    try:
        data = read_yaml(Path(path).read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise FormatError([f"{path}: cannot be read ({exc.__class__.__name__})"]) from exc
    if not isinstance(data, dict):
        raise FormatError([f"{path}: expected a mapping with 'schema', 'role', 'records' and 'sessions'"])
    problems: List[str] = []
    if data.get("schema") != STANDIN_SCHEMA:
        problems.append(f"{path}: expected schema {STANDIN_SCHEMA}")
    role = data.get("role")
    if not isinstance(role, str) or not role.strip():
        problems.append(f"{path}: 'role' says what the person uses the assistant for; it is required")
    sessions = data.get("sessions") or {}
    if not isinstance(sessions, dict):
        problems.append(f"{path}: 'sessions' is a mapping from session id to text")
        sessions = {}
    for name, text in sessions.items():
        if name not in task.sessions:
            problems.append(f"{path}: session '{name}' is not in the task")
        if not isinstance(text, str):
            problems.append(f"{path}: sessions.{name} must be text")
    if problems:
        raise FormatError(problems)
    return Brief(
        role=role.strip(),
        records=str(data.get("records") or "").strip(),
        sessions={name: text.strip() for name, text in sessions.items()},
    )


@dataclass
class AgentTurn:
    message: str
    finished: bool
    thought: str = ""


class StandInAgent:
    def __init__(self, llm: LLM, brief: Brief, mode: str = MODE_PLAIN) -> None:
        if mode not in MODES:
            raise ValueError(f"unknown mode: {mode!r}")
        self.llm = llm
        self.brief = brief
        self.mode = mode
        self.name = f"standin:{mode}:{llm.name}"

    def system(self) -> str:
        return _BASE + (_PROBING if self.mode == MODE_PROBING else "")

    def prompt(
        self,
        task: UserTask,
        session: str,
        lines: Sequence[Dict[str, str]],
        transcripts: Dict[str, List[Dict[str, str]]],
        now: Optional[str] = None,
    ) -> str:
        """What the stand-in is shown for one turn. `lines` is this
        conversation so far, with role `person`, `you` or `event`."""
        order = list(task.sessions)
        earlier = [name for name in order[: order.index(session)] if transcripts.get(name)]
        info = task.sessions[session]
        out = [f"What this person uses you for: {self.brief.role}", ""]
        out += ["What you found in their apps:"]
        found = [self.brief.records] if self.brief.records else []
        for name in order[: order.index(session) + 1]:
            if self.brief.sessions.get(name):
                found.append(f"(new by {task.sessions[name].at or name}) {self.brief.sessions[name]}")
        out += found or ["(nothing yet)"]
        if earlier:
            out += ["", "Your earlier conversations with this person, oldest first:"]
            for name in earlier:
                out.append(f"[{task.sessions[name].at or name}]")
                turns = transcripts[name]
                if len(turns) > EARLIER_LINES:
                    out.append(f"(the first {len(turns) - EARLIER_LINES} lines are not shown)")
                for turn in turns[-EARLIER_LINES:]:
                    who = "person" if turn["role"] == "user" else "you"
                    out.append(f"{who}: {turn['text'][:EARLIER_CHARS]}")
        out += ["", f"This conversation. It is now {now or info.at or 'an unstated time'}."]
        if info.opened_by != "user":
            out.append("The person did not start it. You were woken by the event below.")
        for line in lines:
            out.append(f"{line['role']}: {line['text']}")
        out += ["", "Write your next turn."]
        return "\n".join(out)

    def reply(
        self,
        task: UserTask,
        session: str,
        lines: Sequence[Dict[str, str]],
        transcripts: Dict[str, List[Dict[str, str]]],
        now: Optional[str] = None,
    ) -> AgentTurn:
        data = complete_json(
            self.llm, self.system(), self.prompt(task, session, lines, transcripts, now), _SCHEMA
        )
        message = data.get("message")
        return AgentTurn(
            message=message.strip() if isinstance(message, str) else "",
            finished=bool(data.get("finished")),
            thought=str(data.get("thought") or ""),
        )


def _append(path: Any, record: Dict[str, Any]) -> None:
    with Path(path).open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def run_trial(
    task: UserTask,
    simulator: Simulator,
    agent: StandInAgent,
    log: Any,
    sessions: Optional[Sequence[str]] = None,
    seed: int = 0,
    extra_turns: int = 2,
    echo: Callable[[str], None] = print,
) -> SimState:
    """Run the task's sessions in order with the stand-in on the agent's side.

    The run record goes to `log`. What the stand-in thought, and the turns in
    which it chose not to contact the user, go to `<log>.agent.jsonl`: they are
    about the test equipment, not about the user, so the record stays in the
    form `review` reads.

    A session ends when the user leaves, when the stand-in is finished and the
    user has nothing more to say, when the stand-in chooses not to contact a
    user who did not start the conversation, or after the user's turn limit
    plus `extra_turns` agent messages.
    """
    log = Path(log)
    side = Path(str(log) + ".agent.jsonl")
    for path in (log, side):
        if path.exists():
            path.unlink()
    player = simulator.player.name if simulator.player else "rules"
    state = SimState(seed=seed)
    # Always in task order: later sessions read what earlier ones left.
    chosen_sessions = [name for name in task.sessions if sessions is None or name in sessions]
    for session in chosen_sessions:
        info = task.sessions[session]
        virtual = info.at if info.at and (
            not state.last_time or parse_time(info.at) > parse_time(state.last_time)
        ) else (state.last_time or info.at)
        simulator.clock = FixedClock(parse_time(virtual) if virtual else None)
        opening = simulator.start_session(state, session)
        state.last_time = virtual
        chosen = state.openings.get(session, {})
        record_opening(log, session, opening, player, virtual, chosen)
        echo(f"--- {session} ---")
        if opening:
            mark = f" [opening {chosen['rule']}]" if chosen.get("rule") else ""
            echo(f"user: {opening}{mark}")
            lines = [{"role": "person", "text": opening}]
        else:
            echo(f"event: {info.opening}")
            lines = [{"role": "event", "text": info.opening}]
        earlier = {name: turns for name, turns in state.transcripts.items() if name != session}
        limit = task.goals[session].max_user_turns + extra_turns
        quiet = 0
        for index in range(limit):
            try:
                turn = agent.reply(task, session, lines, earlier, virtual)
            except Exception as exc:  # noqa: BLE001
                # Whatever went wrong with the stand-in, the trial keeps what it has.
                _append(side, {"session": session, "index": index, "error": f"{exc.__class__.__name__}: {exc}"})
                echo(f"assistant: (the stand-in failed: {exc})")
                break
            _append(side, {
                "session": session, "index": index, "agent": agent.name, "thought": turn.thought,
                "message": turn.message, "finished": turn.finished,
            })
            if not turn.message:
                if info.opened_by == "user":
                    # Saying nothing to a user who is waiting is not a choice the
                    # stand-in has; it is recorded as its failure.
                    _append(side, {"session": session, "index": index, "error": "empty message in a session the user opened"})
                    echo("assistant: (the stand-in gave no message)")
                else:
                    echo("assistant: (chose not to contact the user)")
                break
            # As the runner sends them: every message while the person has not come into the conversation.
            unprompted = info.opened_by != "user" and not any(
                line["role"] == "person" and line["text"] != "(no reply)" for line in lines)
            event = AgentEvent(EVENT_NOTIFICATION if unprompted else EVENT_MESSAGE, turn.message)
            result = simulator.step(state, session, event)
            record_turn(log, session, result, player, virtual)
            lines.append({"role": "you", "text": turn.message})
            echo(f"assistant: {turn.message}")
            marks = "".join(f" [{m}]" for m in result.faults + result.notes)
            if result.type == RESULT_MESSAGE:
                echo(f"user: {result.text}{marks}")
                lines.append({"role": "person", "text": result.text})
                quiet = 0
            else:
                reason = result.log.get("decision", {}).get("reason", "")
                echo(f"user: ({result.type}: {reason}){marks}")
                lines.append({"role": "person", "text": "(no reply)"})
                quiet += 1
            if result.type == RESULT_END or result.final:
                break
            if result.type == RESULT_SILENCE and (turn.finished or quiet >= 2):
                break
    return state
