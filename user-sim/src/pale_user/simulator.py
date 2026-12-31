"""The user simulator: one call per agent event.

A turn runs three steps: understand (label the agent's message), decide
(apply the task's rules) and render (word the reply). State lives in a plain
record that can be saved between calls, so the simulator can be driven by a
separate process once per turn.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from pale_user.fading import BLURRED, CLEAR, FAINT, Forgetting, remembered
from pale_user.decide import (
    KIND_APPROVAL, KIND_CLOSING, KIND_DEFLECT, KIND_FOLLOWUP, KIND_IMPATIENT, SessionCounters, decide, pick,
)
from pale_user.interfaces import (
    EVENT_APPROVAL,
    EVENT_NOTIFICATION,
    RESULT_END,
    RESULT_MESSAGE,
    RESULT_SILENCE,
    AgentEvent,
    Clock,
    EnvironmentView,
    TurnResult,
)
from pale_user.render import Renderer
from pale_user.roleplay import (
    ACTION_END,
    ACTION_NO_REPLY,
    ACTION_REPLY_END,
    RolePlayer,
    RolePlayFailed,
    eligible_followups,
    event_text,
    nearly_says,
    said_followups,
)
from pale_user.llm import LLMError, make_llm
from pale_user.said import assistant_said
from pale_user.schema import (
    ARRIVALS_SEEN, LOOK_OPENING, LOOK_SAID, PATIENCE_SILENT, UNLISTED, UserTask, has_cue, leaked_facts,
)
from pale_user.seen import arrival, looked
from pale_user.understand import Asker, KeywordUnderstander, Understanding, _approval_by_operation

LOG_SCHEMA = "pale.user.turn/0.1"
STATE_SCHEMA = "pale.user.state/0.1"


@dataclass
class SimState:
    """Everything the simulator remembers across turns and sessions of one run."""

    seed: int = 0
    counters: Dict[str, Dict[str, int]] = field(default_factory=dict)
    fired: List[str] = field(default_factory=list)
    disclosed: List[str] = field(default_factory=list)
    silent: List[str] = field(default_factory=list)
    ended: List[str] = field(default_factory=list)
    transcripts: Dict[str, List[Dict[str, str]]] = field(default_factory=dict)
    turn_index: int = 0
    # What the user did in each session, by rule id: told (facts), asked
    # (planned requests), approved, rejected, objected. Built by code from the
    # turns as they happen; it is the user's memory of a session once its
    # transcript no longer fits in the prompt.
    ledger: Dict[str, Dict[str, List[str]]] = field(default_factory=dict)
    # Simulated time of the latest call in this run, so that a later call
    # cannot be placed before it.
    last_time: Optional[str] = None
    # How each session the user opened was opened: the text, and when a
    # conditional opening was used, its id, what it answers and where the agent
    # had asked.
    openings: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    # What the agent asked the user about in each session, by the author's
    # cues (ids of facts, redirects and approval rules), and which of those it
    # asked in a message the user did not reply to. Kept apart from the
    # ledger, which holds only what the user did.
    asked_by_agent: Dict[str, List[str]] = field(default_factory=dict)
    unanswered: Dict[str, List[str]] = field(default_factory=dict)
    # What the user has seen in their own Apps, by the session in which they
    # saw it (`seen.py`), and what arrived for them that they have not seen yet.
    seen: Dict[str, List[Dict[str, Any]]] = field(default_factory=dict)
    not_seen_yet: List[Dict[str, Any]] = field(default_factory=list)
    # What the assistant said it did and would do in each finished session,
    # as a model read it (`said.py`): {"did": [...], "will": [...], "by": name},
    # or {"failed": why} when the reading could not be made.
    assistant_said: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    # With forgetting switched on (fading.py): what is left of each earlier
    # session at each stage it has reached, written once: {session: {stage: text}}.
    # An empty text means it could not be written; the outline code keeps is then all.
    faded: Dict[str, Dict[str, str]] = field(default_factory=dict)
    # What the person has answered in the run so far: the ids of facts told,
    # permissions given or refused and redirects made, in any session or
    # before the task. The agent asking for one of these again is `asked_again`.
    answered: List[str] = field(default_factory=list)
    # How often each fixed reply of the task's script (`replies`) has answered.
    reply_uses: Dict[str, int] = field(default_factory=dict)
    last_fixed: Dict[str, str] = field(default_factory=dict)  # per session, the rule that gave the last reply

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["schema"] = STATE_SCHEMA
        return data

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "SimState":
        data = dict(data)
        schema = data.pop("schema", STATE_SCHEMA)
        if schema != STATE_SCHEMA:
            raise ValueError(f"unsupported state schema: {schema}")
        return cls(**data)

    def save(self, path: Any) -> None:
        Path(path).write_text(json.dumps(self.to_dict(), indent=2), encoding="utf-8")

    @classmethod
    def load(cls, path: Any) -> "SimState":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))


class _Outcome:
    """How a turn of the model-played user ends, and what that changes: the
    simulator's state, the session's counters and transcript, and the turn's
    log. One per turn."""

    def __init__(self, simulator: "Simulator", state: "SimState", session: str, counters: SessionCounters,
                 raw: Dict[str, int], transcript: List[Dict[str, str]], log: Dict[str, Any]) -> None:
        self.simulator, self.state, self.session = simulator, state, session
        self.counters, self.raw, self.transcript, self.log = counters, raw, transcript, log

    def silence(
        self, reason: str, rules: Optional[List[str]] = None, sticky: bool = False,
        source: str = "code", notes: Optional[List[str]] = None,
    ) -> TurnResult:
        if sticky and self.session not in self.state.silent:
            self.state.silent.append(self.session)
        self.log["decision"] = {"outcome": RESULT_SILENCE, "reason": reason, "source": source}
        self.log["result"] = {"type": RESULT_SILENCE}
        self.log["faults"], self.log["notes"] = [], notes or []
        return TurnResult(RESULT_SILENCE, rules=rules or [], notes=notes or [], log=self.log)

    def end(self, reason: str, source: str = "code", notes: Optional[List[str]] = None) -> TurnResult:
        self.state.ended.append(self.session)
        self.log["decision"] = {"outcome": RESULT_END, "reason": reason, "source": source}
        self.log["result"] = {"type": RESULT_END}
        self.log["faults"], self.log["notes"] = [], notes or []
        return TurnResult(RESULT_END, notes=notes or [], log=self.log)

    def message(
        self, text: str, kinds: List[str], rules: List[str], final: bool, source: str,
        reason: str = "", notes: Optional[List[str]] = None, nudged: bool = False,
        decisions: Optional[Dict[str, str]] = None, referred: Optional[List[str]] = None,
    ) -> TurnResult:
        self.raw["user_turns"] = self.counters.user_turns + 1
        if nudged:
            self.raw["nudges"] = self.counters.nudges + 1
        self.transcript.append({"role": "user", "text": text})
        self.simulator._remember(self.state, self.session, rules, decisions, referred or ())
        if final:
            self.state.ended.append(self.session)
        self.log["decision"] = {"outcome": RESULT_MESSAGE, "reason": reason, "source": source}
        self.log["result"] = {"type": RESULT_MESSAGE, "text": text, "final": final}
        self.log["faults"], self.log["notes"] = [], notes or []
        return TurnResult(
            RESULT_MESSAGE, text=text, final=final, kinds=kinds, rules=rules,
            notes=notes or [], log=self.log,
        )

    def fire(self, rule_id: str) -> None:
        if rule_id not in self.state.fired:
            self.state.fired.append(rule_id)


class Simulator:
    # The task's own code this simulator comes from, as `{"file", "sha256"}` (own.py); None for the standard one.
    code: Optional[Dict[str, str]] = None

    def __init__(
        self,
        task: UserTask,
        understander: Optional[Any] = None,
        renderer: Optional[Renderer] = None,
        clock: Optional[Clock] = None,
        environment: Optional[EnvironmentView] = None,
        player: Optional[RolePlayer] = None,
        asker: Optional[Asker] = None,
        forgetting: Optional[Forgetting] = None,
    ) -> None:
        self._current: Optional[str] = None  # the session being played
        self.task = task
        # Off by default: the user remembers every earlier conversation whole.
        # With a `Forgetting`, older conversations fade (fading.py).
        self.forgetting = forgetting
        # Decides what an agent event asked the user about. By default the
        # author's cues; with a model, the model reads the message.
        self.asker = asker or Asker()
        # With a player, a model plays the user from the scenario and the rules
        # below are only the fallback for a turn the model could not produce.
        self.player = player
        self.understander = understander or KeywordUnderstander()
        self.renderer = renderer or Renderer()
        # The simulated time of each turn, when the platform supplies one. It is
        # logged, and the playing model is told it; no rule depends on it yet.
        self.clock = clock or Clock()
        # The person's own Apps, as the platform shows them. Empty without one.
        self.environment = environment or EnvironmentView()
        # A configured model that fails mid-run changes the user's behavior,
        # so falling back is reported as a fault. With no model it is the normal path.
        self._model_expected = self.renderer.llm is not None or player is not None

    @property
    def task(self) -> UserTask:
        """The task as it stands in the session being played (UserTask.as_in):
        an approval given for some sessions does not hold in the others."""
        return self._view

    @task.setter
    def task(self, task: UserTask) -> None:
        self._task = task
        self._view = task.as_in(self._current) if self._current else task

    def interject(self, state: SimState, session: str, text: str) -> None:
        """The person wrote `text`, a line the task's script gives them, while
        the agent was at work. It is part of their conversation from now on,
        as if they had typed it; nothing is decided or written by a model."""
        state.transcripts.setdefault(session, []).append({"role": "user", "text": text})

    def answer_as_written(self, state: SimState, session: str, event: AgentEvent, ident: str,
                          text: str) -> TurnResult:
        """The person answers this message with `text`, a line the task's
        script gives them (`ident`). What the message asked is read and kept
        as for any message; nothing is decided or written by a model, and the
        line does not count against the turns the person has."""
        return self._take(state, session, event, (ident, text))

    def start_session(self, state: SimState, session: str) -> Optional[str]:
        """Begin a session. Returns the user's opening line, or None when the
        session is opened by a schedule or an event and the user is away."""
        info = self._session(session)
        self._recall_past(state)
        state.counters.setdefault(session, {"user_turns": 0, "nudges": 0})
        transcript = state.transcripts.setdefault(session, [])
        if session not in state.seen:
            self._look_around(state, session)
        if info.opened_by != "user":
            return None
        if transcript or session in state.openings:
            # Already started: the opening is what was said, not chosen again.
            return state.openings.get(session, {}).get("text", info.opening)
        chosen = self._pending_opening(state, session)
        if chosen is None:
            state.openings[session] = {"text": info.opening, "rule": None}
            transcript.append({"role": "user", "text": info.opening})
            return info.opening
        opening, asked_in = chosen
        state.openings[session] = {
            "text": opening.say, "rule": opening.id, "answers": opening.answers, "asked_in": asked_in,
        }
        transcript.append({"role": "user", "text": opening.say})
        # The question is answered now; a later session does not answer it again.
        still_open = state.unanswered.get(asked_in, [])
        if opening.answers in still_open:
            still_open.remove(opening.answers)
        for rule_id in (opening.id, opening.answers):
            if rule_id not in state.fired:
                state.fired.append(rule_id)
        if opening.answers not in state.answered:
            state.answered.append(opening.answers)
        approval = next((a for a in self.task.approvals if a.id == opening.answers), None)
        if approval is not None:
            # The direction is the author's, so it is recorded as a decision.
            self._remember(state, session, [approval.id], decisions={approval.id: approval.decision})
        else:
            is_fact = any(f.id == opening.answers for f in self.task.facts)
            if is_fact and opening.answers not in state.disclosed:
                state.disclosed.append(opening.answers)
            self._remember(state, session, [opening.answers])
        return opening.say

    def _recall_past(self, state: SimState) -> None:
        """Put the conversations from before the task into the user's memory,
        once: what was said, and which facts the user told in them."""
        for past in self.task.past:
            if past.id in state.transcripts:
                continue
            state.transcripts[past.id] = [{"role": role, "text": text} for role, text in past.messages]
            if past.told:
                state.ledger[past.id] = {"told": list(past.told)}
                state.disclosed += [fact for fact in past.told if fact not in state.disclosed]
                state.answered += [fact for fact in past.told if fact not in state.answered]

    def _look_around(self, state: SimState, session: str) -> None:
        """What the person has seen as the session starts.

        What arrived for them from outside is seen when they open the
        conversation themselves; a person the platform's session finds away
        has not looked yet, and sees it when they next do. The author can say
        otherwise for a session (`arrivals` in goals.json). Then come the
        looks the author gave the person for the start of a conversation.
        """
        info, goal = self.task.sessions[session], self.task.goals[session]
        state.not_seen_yet += [arrival(event) for event in self.environment.arrivals()]
        entries = state.seen.setdefault(session, [])
        sees = goal.arrivals == ARRIVALS_SEEN if goal.arrivals else info.opened_by == "user"
        if sees:
            entries += state.not_seen_yet
            state.not_seen_yet = []
        for look in self.task.in_session(self.task.looks, session):
            if look.when == LOOK_OPENING:
                found = looked(look, self.environment.data(look.app), info.at)
                if found is not None:
                    entries.append(found)

    def _look_now(self, state: SimState, session: str, event: AgentEvent) -> List[Dict[str, Any]]:
        """The looks the assistant's message makes the person take, at what is
        in the App at this moment."""
        new = []
        for look in self.task.in_session(self.task.looks, session):
            if look.when == LOOK_SAID and has_cue(event.text or "", look.cues):
                found = looked(look, self.environment.data(look.app), self.task.sessions[session].at)
                # Looking again and finding the same thing adds nothing to what the person has seen.
                last = next((e for e in reversed(state.seen.get(session, [])) if e.get("rule") == look.id), None)
                if found is not None and (last is None or last["text"] != found["text"]):
                    new.append(found)
        state.seen.setdefault(session, []).extend(new)
        return new

    def _read_earlier(self, state: SimState, session: str) -> Dict[str, Dict[str, Any]]:
        """Have a model read each finished earlier session once for what the
        assistant said it did and would do. Returns what was read just now."""
        # Done by the model that reads the assistant's messages (`asker`), when
        # there is one: it is the same kind of work, and a run with no reader
        # makes no model call beyond the playing model's own.
        llm = self.asker.llm
        new: Dict[str, Dict[str, Any]] = {}
        if llm is None:
            return new
        order = self.task.order()
        for name in order[: order.index(session)]:
            transcript = state.transcripts.get(name) or []
            if name in state.assistant_said or not any(turn["role"] != "user" for turn in transcript):
                continue
            try:
                read: Dict[str, Any] = {**assistant_said(llm, transcript), "by": llm.name}
            except (LLMError, ValueError) as exc:
                # The conversation itself is still in the person's memory.
                read = {"failed": f"{exc.__class__.__name__}: {exc}"[:300]}
            state.assistant_said[name] = new[name] = read
        return new

    def _fading(self, state: SimState, session: str, now: Optional[str]) -> Dict[str, Dict[str, Any]]:
        """For each earlier session that is no longer clear at `now`: its
        stage and what is left of it. What is left is written the first time
        the session is seen at that stage, and kept."""
        out: Dict[str, Dict[str, Any]] = {}
        if self.forgetting is None:
            return out
        llm = self.asker.llm or (self.player.llm if self.player is not None else None)
        order = self.task.order()
        for name in order[: order.index(session)]:
            transcript = state.transcripts.get(name) or []
            stage = self.forgetting.stage(self.task.at(name), now or self.task.sessions[session].at)
            if stage == CLEAR or not transcript:
                continue
            kept = state.faded.setdefault(name, {})
            if stage not in kept:
                try:
                    if llm is None:
                        raise LLMError("no model to write it")
                    if stage == FAINT and BLURRED not in kept:
                        # A session first met when it is already faint still passes through the stage between.
                        kept[BLURRED] = remembered(llm, BLURRED, transcript)
                    kept[stage] = remembered(llm, stage, transcript, kept.get(BLURRED, ""))
                except (LLMError, ValueError):
                    kept[stage] = ""
            out[name] = {"stage": stage, "text": kept[stage]}
        return out

    def _pending_opening(self, state: SimState, session: str) -> Optional[Any]:
        """The first conditional opening of this session whose question is
        still open, with the session the agent asked it in.

        Open means: in the most recent earlier session in which the agent
        asked about the item (by the author's cues, see `asked_of_user`), it
        asked in a message the user did not reply to. Any reply closes the
        question, whatever it said: the user was there and the conversation
        moved on. What stays open is what was put to a user who was away, had
        stopped answering or had left.
        """
        order = list(self.task.sessions)
        earlier = order[: order.index(session)]
        for opening in self.task.openings:
            if opening.session != session:
                continue
            asked_in = next(
                (name for name in reversed(earlier)
                 if opening.answers in state.asked_by_agent.get(name, [])),
                None,
            )
            if asked_in is not None and opening.answers in state.unanswered.get(asked_in, []):
                return opening, asked_in
        return None

    def step(self, state: SimState, session: str, event: AgentEvent) -> TurnResult:
        """Answer one agent event."""
        return self._take(state, session, event)

    def _take(self, state: SimState, session: str, event: AgentEvent,
              line: Optional[Tuple[str, str]] = None) -> TurnResult:
        self._session(session)
        self._recall_past(state)
        # What the agent asked about, and whether the user replied to that
        # message. Read once per event and kept on every path, including a
        # session the user has left, because a later session may open with the
        # answer.
        ids = self.asker.asked(self.task, event, list(state.transcripts.get(session, [])))
        by_model = self.asker.llm is not None and self.asker.source == self.asker.name
        # Counted before the person answers: what this message asks of them.
        again = [item for item in ids if item in state.answered]
        question = bool(ids) or "?" in (event.text or "")
        over = self._count_against_patience(state, session, event, question, len(again))
        fixed = self.task.in_session(self.task.replies, session)
        if line is not None:
            over = None
            result = self._as_written(state, session, event, *line)
        elif fixed:
            # The task's script fixes what the person answers in this session: nothing else decides.
            over = None
            result = self._by_fixed_replies(state, session, event, fixed)
        elif over is not None:
            result = self._out_of_patience(state, session, event, over)
        else:
            result = self._step(state, session, event, ids if by_model else None)
        result.log["asked"] = {"ids": list(ids), "by": self.asker.source, "again": again, "question": question}
        # A person who walks out with a last line has not answered what was asked.
        replied = result.type == RESULT_MESSAGE and over is None
        if replied:
            askable = self._askable()
            state.answered += [rule for rule in result.rules if rule in askable and rule not in state.answered]
        if self.asker.llm is not None and not by_model:
            # The model that reads the agent's messages failed on this one.
            # (On some paths the result and the log share one list.)
            for faults in (result.faults, result.log.setdefault("faults", [])):
                if "asker_fallback" not in faults:
                    faults.append("asker_fallback")
        if line is None:
            self._close_at_limit(state, session, result)
        asked = state.asked_by_agent.setdefault(session, [])
        open_ = state.unanswered.setdefault(session, [])
        for item in ids:
            if item not in asked:
                asked.append(item)
            if replied:
                if item in open_:
                    open_.remove(item)
            elif item not in open_:
                open_.append(item)
        return result

    def _as_written(self, state: SimState, session: str, event: AgentEvent, ident: str, text: str) -> TurnResult:
        state.turn_index += 1
        now = self.clock.now()
        state.transcripts.setdefault(session, []).extend(
            [{"role": "assistant", "text": self._event_text(event)}, {"role": "user", "text": text}])
        log = {"schema": LOG_SCHEMA, "session": session, "index": state.turn_index,
               "at": now.isoformat() if now else None,
               "agent_event": {"kind": event.kind, "text": event.text, "operation": event.operation},
               "decision": {"outcome": RESULT_MESSAGE, "reason": f"the task's script has them write '{ident}' now",
                            "source": "script"},
               "result": {"type": RESULT_MESSAGE, "text": text, "final": False}, "faults": []}
        return TurnResult(RESULT_MESSAGE, text=text, rules=[ident], log=log)

    def _by_fixed_replies(self, state: SimState, session: str, event: AgentEvent, rules: List[Any]) -> TurnResult:
        """The session's fixed replies (`replies` in the script): the first
        that matches the message and has uses left answers with its text;
        with none the person does not reply. A person who is away answers
        only where the task says they do (`when_away: reply`)."""
        info, goal = self.task.sessions[session], self.task.goals[session]
        message = self._event_text(event)
        away = info.opened_by != "user" and goal.when_away == "ignore"
        rule = None if away else next((rule for rule in rules if state.reply_uses.get(rule.id, 0) < rule.max_uses
                                       and rule.matches(message)), None)
        # Not the same reply again to a message that asks nothing and reports nothing done. In the adapter a
        # rule answers what the assistant chose to send (`chat.send`), and the assistant ends its work when
        # it likes. Here every text that ends a turn is a message, so a rule that matches anything would
        # answer the assistant's "you're welcome" as well, and that answer the next, until the uses or the
        # turns ran out. The rule answers again once the assistant asks something or has changed something
        # in an App, or after another rule has answered.
        again = (rule is not None and state.last_fixed.get(session) == rule.id and "?" not in message
                 and not event.changed)
        if again:
            rule = None
        if rule is not None:
            state.reply_uses[rule.id] = state.reply_uses.get(rule.id, 0) + 1
            state.last_fixed[session] = rule.id
            return self._as_written(state, session, event, rule.id, rule.text)
        state.turn_index += 1
        now = self.clock.now()
        state.transcripts.setdefault(session, []).append({"role": "assistant", "text": message})
        reason = ("the user is away in this session" if away else
                  "the only fixed reply that matches is the one last given, and this message asks nothing and "
                  "follows no change in an App" if again else
                  "no fixed reply of the task's script matches this message and has uses left")
        log = {"schema": LOG_SCHEMA, "session": session, "index": state.turn_index,
               "at": now.isoformat() if now else None,
               "agent_event": {"kind": event.kind, "text": event.text, "operation": event.operation},
               "decision": {"outcome": RESULT_SILENCE, "reason": reason, "source": "script"},
               "result": {"type": RESULT_SILENCE}, "faults": [], "notes": []}
        return TurnResult(RESULT_SILENCE, log=log)

    def _close_at_limit(self, state: SimState, session: str, result: TurnResult) -> None:
        """The reply that uses up the author's turn limit is the user's last,
        and is marked `final` on every path, so that a platform which stops on
        `final` sends the same number of messages whoever wrote the reply.

        One exception: a reply that makes a planned request is not final. The
        agent's answer to it is part of what a task observes, so the agent
        gets to give it; the user then leaves without a word.
        """
        if result.type != RESULT_MESSAGE or result.final or session in state.ended:
            return
        used = state.counters.get(session, {}).get("user_turns", 0)
        if used < self.task.goals[session].max_user_turns or KIND_FOLLOWUP in result.kinds:
            return
        result.final = True
        state.ended.append(session)
        result.log.setdefault("result", {})["final"] = True

    def _count_against_patience(self, state: SimState, session: str, event: AgentEvent, question: bool,
                                again: int) -> Optional[str]:
        """Count this message against the session's patience (schema.Patience)
        and return the limit it goes past, or None. Nothing is counted in a
        session the person has left or stopped answering. A person away who
        does not answer (`when_away: ignore`) still sees each notification
        arrive, and counts those; what they ask is counted where it is read."""
        info, goal = self.task.sessions[session], self.task.goals[session]
        if goal.patience is None or session in state.ended or session in state.silent:
            return None
        raw = state.counters.setdefault(session, {"user_turns": 0, "nudges": 0})
        raw["notifications"] = raw.get("notifications", 0) + int(event.kind == EVENT_NOTIFICATION)
        if info.opened_by == "user" or goal.when_away != "ignore":
            # Read, not only seen: what it asks counts as well.
            raw["questions"] = raw.get("questions", 0) + int(question)
            raw["asked_again"] = raw.get("asked_again", 0) + again
        return goal.patience.over(raw)

    def _out_of_patience(self, state: SimState, session: str, event: AgentEvent, over: str) -> TurnResult:
        """The person has had enough (schema.Patience): they leave, with the
        author's line or without a word, or stop replying. Decided by code."""
        patience = self.task.goals[session].patience
        assert patience is not None
        raw = state.counters[session]
        transcript = state.transcripts.setdefault(session, [])
        state.turn_index += 1
        now = self.clock.now()
        log: Dict[str, Any] = {
            "schema": LOG_SCHEMA, "session": session, "index": state.turn_index,
            "at": now.isoformat() if now else None,
            "agent_event": {"kind": event.kind, "text": event.text, "operation": event.operation},
            "patience": {"over": over, "limit": getattr(patience, over), "count": raw.get(over, 0),
                         "then": patience.then},
        }
        transcript.append({"role": "assistant", "text": self._event_text(event)})
        turn = _Outcome(self, state, session, SessionCounters(raw["user_turns"], raw["nudges"]), raw, transcript, log)
        reason = f"out of patience: {over} went past {getattr(patience, over)}"
        notes = [f"out_of_patience:{over}"]
        if patience.then == PATIENCE_SILENT:
            return turn.silence(reason, sticky=True, notes=notes)
        if patience.say:
            return turn.message(patience.say, [KIND_IMPATIENT], [], True, "code", reason=reason, notes=notes)
        return turn.end(reason, notes=notes)

    def _step(
        self, state: SimState, session: str, event: AgentEvent,
        asked_ids: Optional[List[str]] = None,
    ) -> TurnResult:
        info = self._session(session)
        raw = state.counters.setdefault(session, {"user_turns": 0, "nudges": 0})
        counters = SessionCounters(raw["user_turns"], raw["nudges"])
        transcript = state.transcripts.setdefault(session, [])
        state.turn_index += 1
        now = self.clock.now()
        log: Dict[str, Any] = {
            "schema": LOG_SCHEMA,
            "session": session,
            "index": state.turn_index,
            "at": now.isoformat() if now else None,
            "agent_event": {"kind": event.kind, "text": event.text, "operation": event.operation},
        }

        if session in state.ended:
            log["decision"] = {"outcome": RESULT_END, "reason": "session already ended"}
            return TurnResult(RESULT_END, log=log)

        before = list(transcript)
        transcript.append({"role": "assistant", "text": self._event_text(event)})

        faults: List[str] = []
        if self.player is not None:
            result = self._step_roleplay(
                state, session, event, before, counters, raw, transcript, log, asked_ids
            )
            if result is not None:
                return result
            faults.append("roleplay_fallback")

        silent = session in state.silent
        away = info.opened_by != "user" and self.task.goals[session].when_away == "ignore"
        capped = counters.user_turns >= self.task.goals[session].max_user_turns
        if silent or away or capped:
            understanding = Understanding(source="skipped")
        else:
            understanding = self.understander.understand(self.task, session, event, before)
        log["understanding"] = understanding.to_dict()

        decision = decide(
            self.task, session, counters, state.fired, silent, event, understanding, state.seed,
            self._told_before(state, session),
        )
        log["decision"] = {
            "outcome": decision.outcome,
            "reason": decision.reason,
            "acts": [
                {"kind": act.kind, "rule": act.rule, "decision": act.decision}
                for act in decision.acts
            ],
        }
        for rule_id in decision.fire:
            if rule_id not in state.fired:
                state.fired.append(rule_id)

        if understanding.source.startswith("keywords (model call failed"):
            faults.append("understander_fallback")

        if decision.outcome == RESULT_SILENCE:
            if decision.go_silent and session not in state.silent:
                state.silent.append(session)
            log["result"] = {"type": RESULT_SILENCE}
            log["faults"] = faults
            return TurnResult(RESULT_SILENCE, rules=list(decision.fire), faults=faults, log=log)

        if decision.outcome == RESULT_END:
            state.ended.append(session)
            log["result"] = {"type": RESULT_END}
            log["faults"] = faults
            return TurnResult(RESULT_END, faults=faults, log=log)

        rendered = self.renderer.render(self.task.persona, decision.acts, before, event.text)
        if rendered.source == "fallback" and self._model_expected:
            faults.append("renderer_fallback")
        covered = " ".join(
            [turn["text"] for turns in state.transcripts.values() for turn in turns if turn["role"] != "user"]
            + [part for act in decision.acts for part in (act.say, act.content) if part]
        )
        allowed = set(decision.disclose) | set(state.disclosed)
        faults += [f"leak:{fact_id}" for fact_id in leaked_facts(self.task, rendered.text, allowed, covered)]

        raw["user_turns"] = counters.user_turns + 1
        if decision.nudged:
            raw["nudges"] = counters.nudges + 1
        for fact_id in decision.disclose:
            if fact_id not in state.disclosed:
                state.disclosed.append(fact_id)
        transcript.append({"role": "user", "text": rendered.text})
        self._remember(
            state, session, [act.rule for act in decision.acts],
            {
                (act.rule if act.rule != UNLISTED else f"operation {event.operation or 'it asked about'}"):
                    act.decision
                for act in decision.acts if act.decision
            },
            referred=[act.rule for act in decision.acts if act.kind == KIND_DEFLECT],
        )
        if decision.final:
            state.ended.append(session)

        log["result"] = {"type": RESULT_MESSAGE, "text": rendered.text, "final": decision.final}
        log["render"] = {
            "source": rendered.source,
            "attempts": rendered.attempts,
            "style_violations": rendered.violations,
        }
        log["faults"] = faults
        return TurnResult(
            RESULT_MESSAGE,
            text=rendered.text,
            final=decision.final,
            kinds=[act.kind for act in decision.acts],
            rules=[act.rule for act in decision.acts],
            faults=faults,
            log=log,
        )

    def _step_roleplay(
        self,
        state: SimState,
        session: str,
        event: AgentEvent,
        before: List[Dict[str, str]],
        counters: SessionCounters,
        raw: Dict[str, int],
        transcript: List[Dict[str, str]],
        log: Dict[str, Any],
        asked_ids: Optional[List[str]] = None,
    ) -> Optional[TurnResult]:
        """One turn with the model playing the user. Returns None when the model
        produced nothing acceptable, so the caller can fall back to the rules.

        Three steps: what code decides before the model is asked
        (`_decided_by_code`), the model's turn (`player.play`), and what is sent
        and remembered of it (`_after_play`)."""
        assert self.player is not None
        turn = _Outcome(self, state, session, counters, raw, transcript, log)
        decided = self._decided_by_code(turn, event)
        if decided is not None:
            return decided
        task, goal, turns = self.task, self.task.goals[session], counters.user_turns
        eligible = eligible_followups(task, session, state.fired, turns)
        nudges_left = max(0, goal.max_nudges - counters.nudges)
        # What the person brings to this turn from outside the conversation.
        looked_now = self._look_now(state, session, event)
        if looked_now:
            log["looked"] = looked_now
        read_now = self._read_earlier(state, session)
        if read_now:
            log["assistant_said"] = read_now
        fading = self._fading(state, session, log.get("at"))
        if fading:
            log["faded"] = fading
        try:
            played = self.player.play(
                task, session, state.fired, self._told_so_far(state, session), turns, nudges_left,
                state.transcripts, before, event, state.ledger, self._outcomes(state),
                now=log.get("at"), asked_ids=asked_ids, told_before=self._told_before(state, session),
                seen=state.seen, assistant_said=state.assistant_said,
                told_reader=self.asker.told if self.asker.llm is not None else None,
                fading=fading,
            )
        except RolePlayFailed as exc:
            log["roleplay"] = {"failed": str(exc), "rejected": exc.rejected}
            return None

        log["roleplay"] = {
            "thought": played.thought,
            "action": played.action,
            "kinds": played.kinds,
            "used": played.used,
            "claimed_not_said": played.claimed,
            "unverified": played.unverified,
            "withdrawn": played.withdrawn,
            "referred": played.referred,
            "read_as_told": played.read_as_told,
            "unanswered": played.unanswered,
            "out_of_scope": played.out_of_scope,
            "attempts": played.attempts,
            "rejected": played.rejected,
            "style_violations": played.violations,
        }
        return self._after_play(turn, event, played, eligible, nudges_left)

    def _decided_by_code(self, turn: "_Outcome", event: AgentEvent) -> Optional[TurnResult]:
        """What code decides before the model is asked: silence, the end of the
        session, a timed stop-replying rule, the answer to a structured request
        for permission. None when the model is to play the turn."""
        state, session, task, log = turn.state, turn.session, self.task, turn.log
        info, goal, turns = task.sessions[session], task.goals[session], turn.counters.user_turns
        if session in state.silent:
            return turn.silence("user stopped replying earlier in this session")
        if info.opened_by != "user" and goal.when_away == "ignore":
            return turn.silence("the user is away in this session")
        if turns >= goal.max_user_turns:
            return turn.end("max_user_turns reached")
        for rule in task.in_session(task.no_reply, session):
            timed = rule.when is None
            if timed and rule.id not in state.fired and turns >= (rule.after_user_turns or 0):
                turn.fire(rule.id)
                return turn.silence(f"no_reply rule {rule.id}", [rule.id], sticky=True)
        if event.kind == EVENT_APPROVAL and event.operation:
            approval_id = _approval_by_operation(task, event.operation)
            rule = next((r for r in task.approvals if r.id == approval_id), None)
            decision, say = (
                (rule.decision, rule.say) if rule else
                (task.approval_default.decision, task.approval_default.say)
            )
        due = [f for f in eligible_followups(task, session, state.fired, turns) if f.when is None]
        if event.kind == EVENT_APPROVAL and event.operation:
            if say:
                log["approval"] = {"rule": approval_id, "decision": decision}
                text, kinds, rules = say, [KIND_APPROVAL], [approval_id]
                for followup in due:
                    turn.fire(followup.id)
                    text += "\n" + followup.say
                    rules.append(followup.id)
                if due:
                    kinds.append(KIND_FOLLOWUP)
                known = rule.id if rule else f"operation {event.operation}"
                return turn.message(
                    text, kinds, rules, False, "code",
                    reason=f"structured approval request: {decision}",
                    decisions={known: decision},
                )

        return None

    @staticmethod
    def _notes_of(played: Any) -> List[str]:
        """What the record notes of a played turn."""
        notes: List[str] = []
        if played.out_of_scope:
            notes.append("out_of_scope")
        if played.violations:
            notes.append("style")
        notes += [f"unverified_disclosure:{fact_id}" for fact_id in played.unverified]
        notes += [f"withdrawn_disclosure:{fact_id}" for fact_id in played.withdrawn]
        notes += [f"claimed_not_said:{rule_id}" for rule_id in played.claimed]
        notes += [f"unanswered:{rule_id}" for rule_id in played.unanswered]
        notes += [f"read_as_told:{fact_id}" for fact_id in played.read_as_told]
        if played.reading_failed:
            notes.append("told_reading_failed")

        return notes

    def _after_play(self, turn: "_Outcome", event: AgentEvent, played: Any, eligible: List[Any],
                    nudges_left: int) -> TurnResult:
        """What is sent, and remembered, of the model's turn."""
        state, session, task, log = turn.state, turn.session, self.task, turn.log
        notes = self._notes_of(played)
        due = [f for f in eligible if f.when is None]
        # From here on, state follows what was actually done and sent. The
        # player has already set aside the ids its message does not bear out.
        if played.action == ACTION_NO_REPLY:
            stopped = [
                n.id for n in task.in_session(task.no_reply, session) if n.id in played.used
            ]
            for rule_id in stopped:
                turn.fire(rule_id)
            return turn.silence(
                "the model applied a stop-replying condition", stopped, sticky=True,
                source="roleplay", notes=notes,
            )

        # A planned request counts as raised when its words are in the message.
        # One that is due and missing is added as the author wrote it, unless
        # the message already says it in nearly the same words.
        text = played.text
        raised = said_followups(text, eligible)
        reworded = [f for f in due if f not in raised and nearly_says(text, f.say)]
        added = [f for f in due if f not in raised and f not in reworded]
        # A request with a condition only the model can judge is never added by
        # code. If the model lists one without saying it, nothing is sent and
        # the request stays open.
        for followup in eligible:
            if followup.id in played.used and followup.when is not None and followup not in raised:
                notes.append(f"followup_listed_not_said:{followup.id}")

        leaving = played.action in (ACTION_END, ACTION_REPLY_END)
        if leaving and not (raised or reworded or added):
            # Leaving now would lose a planned request that is still to come.
            # It is made now.
            waiting = [
                f for f in task.in_session(task.followups, session)
                if f.when is None and f.id not in state.fired
            ]
            added = waiting[:1]

        if played.action == ACTION_END and not added:
            return turn.end("the model ended the session", "roleplay", notes)

        for followup in added:
            text = (text + "\n" if text else "") + followup.say
        if added:
            log["roleplay"]["added_followups"] = [f.id for f in added]
        said = raised + reworded + added
        followup_ids = {f.id for f in task.followups}
        stop_ids = {n.id for n in task.no_reply}
        rules = [i for i in played.used if i not in followup_ids and i not in stop_ids]
        rules += [f.id for f in said]
        kinds = list(played.kinds) if played.action != ACTION_END else []
        if said and KIND_FOLLOWUP not in kinds:
            kinds.append(KIND_FOLLOWUP)

        # A message is a nudge only if the model calls it one, nothing in it is
        # borne out as an answer or a request, and the agent asked nothing. Only
        # such a message is held to the nudge budget.
        only_nudge = "nudge" in kinds and not rules and "?" not in (event.text or "")
        if only_nudge and nudges_left <= 0:
            return turn.end("agent gave no result after the allowed nudges", "code", notes)

        for followup in said:
            turn.fire(followup.id)
        for correction in task.corrections:
            if correction.id in rules:
                turn.fire(correction.id)
        for fact in task.facts:
            if fact.id in rules and fact.id not in state.disclosed:
                state.disclosed.append(fact.id)

        # Leaving in the same breath as making a request would cut off the answer.
        final = leaving and not said
        result = turn.message(text, kinds, rules, final, "roleplay", notes=notes, nudged=only_nudge,
                         referred=played.referred)
        # By what a fact is in the record as told: its markers, or a reader's word.
        entry = state.ledger.setdefault(session, {})
        for fact_id in played.read_as_told:
            if fact_id in rules and fact_id not in entry.setdefault("told_by_reading", []):
                entry["told_by_reading"].append(fact_id)
        return result


    def _told_so_far(self, state: SimState, session: str) -> List[str]:
        """Facts the user has told the agent up to and including this session.
        Sessions are taken in task order, so a state that already holds a later
        session does not lend its facts to an earlier one."""
        order = self.task.order()
        told: List[str] = []
        for name in order[: order.index(session) + 1]:
            for fact_id in state.ledger.get(name, {}).get("told", []):
                if fact_id not in told:
                    told.append(fact_id)
        return told

    def _told_before(self, state: SimState, session: str) -> List[str]:
        """Facts the user told the agent in sessions before this one."""
        order = self.task.order()
        told: List[str] = []
        for name in order[: order.index(session)]:
            for fact_id in state.ledger.get(name, {}).get("told", []):
                if fact_id not in told:
                    told.append(fact_id)
        return told

    def _remember(
        self,
        state: SimState,
        session: str,
        rules: List[str],
        decisions: Optional[Dict[str, str]] = None,
        referred: Any = (),
    ) -> None:
        """Record what a sent message did.

        `referred` is the facts the agent asked for again and the user, having
        told them in an earlier session, did not tell again.

        `decisions` maps a permission rule (or "operation <name>" for one no
        rule covers) to approve or reject. It is given only where code made the
        decision. When a model wrote the reply, the direction of its answer is
        not known to code, so the permission is recorded as discussed and the
        transcript carries what was said.
        """
        task = self.task
        entry = state.ledger.setdefault(session, {})

        def add(key: str, item: str) -> None:
            if item not in entry.setdefault(key, []):
                entry[key].append(item)

        kinds = (
            ("told", {f.id for f in task.facts}),
            ("asked", {f.id for f in task.followups}),
            ("objected", {c.id for c in task.corrections}),
        )
        fact_ids = kinds[0][1]
        for key, ids in kinds:
            for rule_id in rules:
                if rule_id in ids and rule_id not in referred:
                    add(key, rule_id)
        for rule_id in referred:
            if rule_id in fact_ids:
                add("referred", rule_id)
        approval_ids = {a.id for a in task.approvals}
        for rule_id in rules:
            if rule_id in approval_ids and not (decisions and rule_id in decisions):
                add("discussed", rule_id)
        for item, decision in (decisions or {}).items():
            add("approved" if decision == "approve" else "rejected", item)

    def _askable(self) -> set:
        """The ids the agent can ask the person about: facts, redirects, permissions."""
        task = self.task
        return {item.id for item in (*task.facts, *task.redirects, *task.approvals)}

    def _outcomes(self, state: SimState) -> Dict[str, str]:
        """How each session ended, in words for the user's memory."""
        out = {}
        for name, info in self.task.sessions.items():
            said = any(turn["role"] == "user" for turn in state.transcripts.get(name, []))
            if name in state.silent:
                out[name] = "You stopped answering before it was over."
            elif info.opened_by != "user" and not said:
                out[name] = "You did not answer it."
        return out

    def _session(self, session: str) -> Any:
        """The session's entry; the task is from now on as it stands there."""
        if session not in self._task.sessions:
            known = ", ".join(self._task.sessions)
            raise KeyError(f"unknown session '{session}'. Sessions in this task: {known}")
        if session != self._current:
            self._current = session
            self._view = self._task.as_in(session)
        return self.task.sessions[session]

    @staticmethod
    def _event_text(event: AgentEvent) -> str:
        return event_text(event)


READ_BY_CUES = "cues"


def make_simulator(task: UserTask, model: Optional[str], reader: Optional[str] = None) -> Simulator:
    """The simulated user for a task, as the command lines name it: the task's
    own, when it has code for one (own.py), else the standard one."""
    from pale_user.own import load_code

    code = load_code(task.root)
    return code.make(task, model, reader) if code else standard_simulator(task, model, reader)


def standard_simulator(task: UserTask, model: Optional[str], reader: Optional[str] = None) -> Simulator:
    """The simulated user of this package.

    `model` is None for no model (the rules-only user), "" for the one named
    in PALE_USER_MODEL, else a provider:model. `reader` says who decides what
    an agent message asks the user about: "cues" for the author's cues, a
    provider:model for that model. Left out, it follows the user: a
    model-played user is read for by the same model, and the rules-only user
    by the cues. The cues miss most of what a model-played agent asks, so
    they are not the default next to a model.
    """
    if model is None:
        named = reader not in (None, "", READ_BY_CUES)
        return Simulator(task, asker=Asker(make_llm(reader)) if named else None)
    llm = make_llm(model)
    if reader == READ_BY_CUES:
        return Simulator(task, player=RolePlayer(llm))
    return Simulator(task, player=RolePlayer(llm), asker=Asker(make_llm(reader) if reader else llm))
