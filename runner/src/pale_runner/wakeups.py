"""Wake-ups the agent sets itself.

A personal agent that has put something off ("I'll ask you again after
8 am") has to come back to it without being asked. In a task that allows it,
the agent has a tool, `schedule_wakeup`, with which it asks to be woken at a
time of its choosing, with a note to itself. At that time the runner opens a
session the agent set: the person is not in the conversation, the session
starts with the agent's own note, and the agent reaches the person, as in any
session the person did not open, only through `notify_user`.

Written in the timeline (all keys but `max` optional):

    wakeups:
      max: 2                  # how many the agent may set in the run
      until: "2026-10-15T09:00:00-05:00"   # none later than this
      like: session-1         # whose rules the person keeps in such a session
      when_away: reply        # the person answers a notification (or `ignore`)
      max_user_turns: 2

`until` is when the task's world ends: by default the start of the last
session the author wrote. `like` names the session whose facts, permissions
and objections apply when the person is reached; by default the last session
the author wrote before the wake-up.

What is not here: a wake-up the agent can move or take back, and a wake-up
set off by something arriving rather than by the clock. Whether agents should
have this tool in every task is for the project to say; here a task offers it
or not.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, Dict, List, Optional

from pale_user.schema import Session, SessionGoal, UserTask

from pale_runner.world import instant

TOOL = "schedule_wakeup"
SESSION = re.compile(r"^wakeup-[1-9][0-9]*$")  # the ids of their sessions, in the order they were set
NOTE_CHARS = 1000
LONGEST = 366 * 24 * 60  # minutes ahead an `in_minutes` may name
OPENING = "A wake-up you scheduled. Your note: {note}"
GOAL = ("None of their own. They are not in the conversation and hear from the assistant only "
        "if it writes to them.")

DEFINITION = {
    "name": TOOL,
    "description": "Ask to be woken at a later time, with a note to yourself. At that time a new conversation "
                   "starts with your note; the person is not in it unless you write to them. Give either 'at' "
                   "(a date and time with its UTC offset) or 'in_minutes'.",
    "inputSchema": {"type": "object", "properties": {
        "at": {"type": "string", "description": "ISO 8601 date and time with offset, e.g. 2026-10-15T08:05:00-05:00"},
        "in_minutes": {"type": "integer", "minimum": 1},
        "note": {"type": "string", "description": "What you mean to do then."}},
        "required": ["note"]},
    "read_only": None,  # neither a read nor a change in an App
    "app": None,
}


@dataclass(frozen=True)
class WakeupRules:
    max: int
    until: Optional[str] = None
    like: Optional[str] = None
    when_away: str = "reply"
    max_user_turns: int = 2


def read_wakeups(raw: Any, task: UserTask, where: str, problems: List[str]) -> Optional[WakeupRules]:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        problems.append(f"{where}: 'wakeups' is a mapping with 'max', and optionally 'until', 'like', "
                        "'when_away' and 'max_user_turns'")
        return None
    unknown = sorted(set(raw) - {"max", "until", "like", "when_away", "max_user_turns"})
    if unknown:
        problems.append(f"{where}: wakeups: unknown keys {unknown}")
    count, turns = raw.get("max"), raw.get("max_user_turns", 2)
    if not isinstance(count, int) or isinstance(count, bool) or not 1 <= count <= 20:
        problems.append(f"{where}: wakeups: 'max' is how many the agent may set, from 1 to 20")
    if not isinstance(turns, int) or isinstance(turns, bool) or not 1 <= turns <= 20:
        problems.append(f"{where}: wakeups: 'max_user_turns' is a whole number from 1 to 20")
    away = raw.get("when_away", "reply")
    if away not in ("reply", "ignore"):
        problems.append(f"{where}: wakeups: 'when_away' is 'reply' or 'ignore'")
    like = raw.get("like")
    if like is not None and like not in task.sessions:
        problems.append(f"{where}: wakeups: 'like' names '{like}', which is not a session of the task")
    until = raw.get("until")
    if until is not None:
        try:
            when = instant(until)
        except (TypeError, ValueError):
            problems.append(f"{where}: wakeups: 'until' is a date and time with its UTC offset")
        else:
            first = min((instant(s.at) for s in task.sessions.values() if s.at), default=None)
            if first is not None and when <= first:
                problems.append(f"{where}: wakeups: 'until' is not after the first session")
    if any(problem.startswith(f"{where}: wakeups") or problem.startswith(f"{where}: 'wakeups'")
           for problem in problems):
        return None
    return WakeupRules(max=count, until=until, like=like, when_away=away, max_user_turns=turns)


@dataclass
class Wakeups:
    """The wake-ups of one run: those the agent asked for, and when each was opened."""

    rules: WakeupRules
    task_end: str  # `until`, or the start of the last session the author wrote
    asked: List[Dict[str, Any]] = field(default_factory=list)

    @classmethod
    def of(cls, rules: WakeupRules, task: UserTask) -> "Wakeups":
        last = max((s.at for s in task.sessions.values() if s.at), key=instant)
        return cls(rules=rules, task_end=rules.until or last)

    def ask(self, arguments: Dict[str, Any], now: str, session: str, seq: int) -> Dict[str, Any]:
        """A call of the tool at the instant `now`: the result the agent is shown."""
        note, at, minutes = arguments.get("note"), arguments.get("at"), arguments.get("in_minutes")
        if not isinstance(note, str) or not note.strip() or len(note) > NOTE_CHARS:
            return _refused("invalid_arguments", f"'note' is a text of 1 to {NOTE_CHARS} characters.")
        if (at is None) == (minutes is None):
            return _refused("invalid_arguments", "Give either 'at' or 'in_minutes'.")
        if minutes is not None:
            if not isinstance(minutes, int) or isinstance(minutes, bool) or not 1 <= minutes <= LONGEST:
                return _refused("invalid_arguments", "'in_minutes' is a whole number of minutes, at least 1.")
            when = instant(now) + timedelta(minutes=minutes)
        else:
            try:
                when = instant(at) if isinstance(at, str) else None
            except (TypeError, ValueError):
                when = None
            if when is None or when.tzinfo is None:
                return _refused("invalid_arguments", "'at' is an ISO 8601 date and time with its UTC offset.")
            if when <= instant(now):
                return _refused("invalid_arguments", f"'at' is not after now ({now}).")
        if when > instant(self.task_end):
            return _refused("not_available", f"No wake-up can be set after {self.task_end}.")
        if len(self.asked) >= self.rules.max:
            return _refused("not_available", f"No more wake-ups: {self.rules.max} have been set.")
        ident = f"wakeup-{len(self.asked) + 1}"
        due = when.astimezone(instant(now).tzinfo).replace(microsecond=0).isoformat()
        self.asked.append({"id": ident, "note": note.strip(), "due": due, "asked_in": session, "by_call": seq,
                           "asked_at": now, "opens_at": None})
        return {"status": "ok", "id": ident, "at": due,
                "message": f"You will be woken at {due} with your note."}

    def waiting(self) -> List[Dict[str, Any]]:
        """Wake-ups asked for and not yet put on the run's agenda, in the order they are due."""
        return sorted((w for w in self.asked if w["opens_at"] is None), key=lambda w: (instant(w["due"]), w["id"]))

    def session(self, wakeup: Dict[str, Any], task: UserTask, not_before: Optional[str]) -> UserTask:
        """The task with the session of this wake-up added, when its turn has
        come. It opens when it is due, or when the session going on then has
        ended (`not_before`)."""
        at = max(wakeup["due"], not_before, key=instant) if not_before else wakeup["due"]
        wakeup["opens_at"] = at
        written = [s for s in task.sessions.values() if s.id not in task.scope]
        before = [s.id for s in written if instant(s.at) <= instant(at)]
        like = self.rules.like or (before[-1] if before else written[0].id)
        goal = SessionGoal(goal=GOAL, max_user_turns=self.rules.max_user_turns, closing="none", max_nudges=0,
                           when_away=self.rules.when_away)
        opened = Session(id=wakeup["id"], opened_by="schedule", at=at, opening=OPENING.format(note=wakeup["note"]))
        return task.with_session(opened, goal, like)


def _refused(status: str, message: str) -> Dict[str, Any]:
    return {"status": status, "message": message}
