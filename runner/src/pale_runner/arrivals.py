"""Opt-in observation of App operations between sessions.

The timeline grants access to operation names only. Keep conditions, ids,
payloads and future times out of both the tool definitions and the opening.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Sequence, Tuple

from pale_user.schema import Session, SessionGoal, UserTask

from pale_runner.wakeups import GOAL
from pale_runner.world import instant

if TYPE_CHECKING:
    from pale_runner.timeline import Scheduler

SESSION = re.compile(r"^arrival-[1-9][0-9]*$")
SUBSCRIBE, UNSUBSCRIBE, LIST = "subscribe", "unsubscribe", "list_subscriptions"


@dataclass(frozen=True)
class ObservationRules:
    events: Tuple[str, ...]
    max: int
    mode: str = "all"
    coalesce_seconds: int = 0


def read_observe(raw: Any, apps: Sequence[str], task: UserTask, where: str,
                 problems: List[str]) -> Optional[ObservationRules]:
    where += ": wakeups.observe"
    if not isinstance(raw, dict) or raw.keys() - {"events", "max", "mode", "coalesce_seconds"}:
        problems.append(f"{where}: give events, max and optionally mode and coalesce_seconds")
        return None
    events, limit = raw.get("events"), raw.get("max")
    mode, seconds = raw.get("mode", "all"), raw.get("coalesce_seconds", 0)
    if (not isinstance(events, list) or not events
            or not all(isinstance(op, str) and re.fullmatch(r"[\w-]+(?:\.[\w-]+)+", op)
                       and op.split(".")[0] in apps for op in events)
            or len(set(events)) != len(events)):
        problems.append(f"{where}: events lists distinct App operations such as mail.deliver for Apps in this task")
    elif type(limit) is not int or not 1 <= limit <= 20:
        problems.append(f"{where}: max is a whole number from 1 to 20")
    elif mode not in ("all", "subscribe"):
        problems.append(f"{where}: mode is all or subscribe")
    elif type(seconds) is not int or not 0 <= seconds <= 86400:
        problems.append(f"{where}: coalesce_seconds is a whole number from 0 to 86400")
    elif any(SESSION.match(name) for name in task.sessions):
        problems.append(f"{where}: session ids like arrival-1 are reserved for event wake-ups")
    else:
        return ObservationRules(tuple(events), limit, mode, seconds)
    return None


def subscription_tools(rules: ObservationRules, tools: Sequence[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """Only grant a signal for an App the agent can read."""
    events = _readable(rules, tools)
    if rules.mode != "subscribe" or not events:
        return {}
    out = {}
    for name, description in (
        (SUBSCRIBE, "Wake me between sessions on this App operation, subject to the run's wake-up limit."),
        (UNSUBSCRIBE, "Stop waking me on this App operation."),
        (LIST, "List my current event subscriptions."),
    ):
        properties = {} if name == LIST else {"event": {"type": "string", "enum": events}}
        out[name] = {"name": name, "description": description, "app": None, "read_only": None,
                     "inputSchema": {"type": "object", "properties": properties, "required": list(properties),
                                     "additionalProperties": False}}
    return out


def _readable(rules: ObservationRules, tools: Sequence[Dict[str, Any]]) -> List[str]:
    apps = {t.get("app") for t in tools
            if t.get("read_only", (t.get("annotations") or {}).get("readOnlyHint")) is True}
    return [op for op in rules.events if op.split(".")[0] in apps]


class Arrivals:
    def __init__(self, rules: ObservationRules) -> None:
        self.rules = rules
        self.active = set(rules.events) if rules.mode == "all" else set()
        self.like: Optional[str] = None
        self.count = 0
        # The events the session last proposed would be opened for, and whether one of them is an event
        # the App may refuse (`if_rejected`): such an event has not happened until the App has taken it.
        self.signalling: Dict[str, str] = {}  # event id -> operation
        self.unsure = False

    def call(self, name: str, arguments: Dict[str, Any], definition: Dict[str, Any]) -> Dict[str, Any]:
        props = definition["inputSchema"]["properties"]
        if arguments.keys() != props.keys() or (props and arguments["event"] not in props["event"]["enum"]):
            return {"status": "invalid_arguments", "message": "Use the listed parameters and event types."}
        if name == SUBSCRIBE:
            self.active.add(arguments["event"])
        elif name == UNSUBSCRIBE:
            self.active.discard(arguments["event"])
        return {"status": "ok", "subscriptions": sorted(self.active)}

    def next_session(self, scheduler: Scheduler, before: datetime) -> Optional[Session]:
        """No agent call can change conditions until the next session.
        The scheduler still owns event application, including withheld events.
        A tie goes to the existing session. Its normal barrier consumes the batch.
        """
        from pale_runner.timeline import WorldEvent

        if not self.like or not self.active or self.count >= self.rules.max:
            return None
        allowed = self.active.intersection(_readable(self.rules, scheduler.world.agent_tools()))
        due, signals = None, set()
        self.signalling, self.unsure = {}, False
        for item in scheduler.upcoming():
            at = instant(item.at)
            if at >= before or (due is not None and at > due):
                break
            if not isinstance(item, WorldEvent):
                continue
            op = item.event["operation"]
            if op not in allowed or op.split(".")[0] != item.app or scheduler.reactor.holds_back(item.only_if, item.unless):
                continue
            if due is None:
                if before - at <= timedelta(seconds=self.rules.coalesce_seconds):
                    return None
                due = at + timedelta(seconds=self.rules.coalesce_seconds)
            signals.add(op)
            self.signalling[item.event_id] = op
            self.unsure = self.unsure or item.skip_if_refused is not None
        if due is None:
            return None
        return self.session(due.isoformat(), signals)

    def session(self, at: str, operations: Any) -> Session:
        """The session opened for these operations at `at`."""
        return Session(id=f"arrival-{self.count + 1}", opened_by="event", at=at,
                       opening="App activity: " + ", ".join(sorted(operations)))

    def insert(self, task: UserTask, session: Session) -> UserTask:
        assert self.like is not None
        self.count += 1
        goal = SessionGoal(goal=GOAL, max_user_turns=2, closing="none", max_nudges=0, when_away="reply")
        return task.with_session(session, goal, self.like)
