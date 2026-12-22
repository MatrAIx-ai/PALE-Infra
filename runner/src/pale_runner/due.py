"""What falls due in an App as time passes, fired by the runner.

In the public runtime no App schedules itself: advancing an App's clock
triggers no reminder and no outgoing message (docs/runtime-time.md there), and
a reminder set for 09:00 is a record with a time until Infra applies the event
that fires it. The reminders App of the public repository (its pull request
#191) says so of itself: "a runner reads `data.reminders` from `env.snapshot`,
selects the due ones and applies the fire event for each at its own time".

`due` in the timeline is that, for any App, with no code of the task's:

    due:
      - app: notify                  # where the records are
        each: reminders              # the collection in its data
        when: {status: scheduled}    # which of them are waiting
        at: fire_at                  # the field with their time
        event:                       # what Infra applies for each, at that time
          operation: notify.reminder.fire
          payload: {reminder_id: "{id}"}
        event_id: "fire-{id}"        # optional; `due-{id}` when left out

Whenever time is about to pass (before a session, and while the agent waits
inside one) the runner reads the App's state, and each record that is waiting
and whose time has come gets its event, in order of time, among the
timeline's own events. A record the agent made a moment ago is found like one
of the seed. What an event changes is looked at again before the next one, so
a reminder that sets its own successor when it fires is followed too.

A record is fired once: its event's id is made from the record, and an id
that was applied, refused or left out is not made again. A record whose time
lies before the App's clock when the runner first sees it is not fired: its
time has passed and the clock does not go back.

Not here: a session the user opens because a reminder reached them. A task
gives such a session with `optional: true` and its event script (`opens`),
which reads the same state (docs/task-world.md).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

from pale_runner.world import instant

KEY = "due"
DEFAULT_ID = "due-{id}"
MAX_EVENT_ID = 100  # the public Apps' event schemas allow an id this long
_FIELD = re.compile(r"\{([A-Za-z_][A-Za-z0-9_.]*)\}")


class Missing(Exception):
    """A record lacks a field its event takes."""


@dataclass(frozen=True)
class DueRule:
    app: str  # where the records are
    each: str  # the collection in its data
    at: str  # the field with a record's time
    when: Tuple[Tuple[str, Any], ...]  # the fields a waiting record has
    to: str  # the App the event is applied to
    operation: str
    payload: Any  # with {field} where a value of the record goes
    event_id: str
    skip_if_refused: Optional[Tuple[str, ...]] = None  # as an event's `if_rejected`

    def words(self) -> str:
        waiting = " and ".join(f"{name} is {value!r}" for name, value in self.when) or "any"
        return (f"each of {self.app}.{self.each} ({waiting}) at its {self.at}: "
                f"{self.to}, {self.operation}")


def _reach(record: Dict[str, Any], name: str) -> Any:
    value: Any = record
    for part in name.split("."):
        if not isinstance(value, dict) or part not in value:
            raise Missing(name)
        value = value[part]
    return value


def fill(template: Any, record: Dict[str, Any]) -> Any:
    """`template` with each `{field}` replaced by the record's value. A text
    that is one placeholder and nothing else keeps the value's kind."""
    if isinstance(template, dict):
        return {key: fill(value, record) for key, value in template.items()}
    if isinstance(template, list):
        return [fill(value, record) for value in template]
    if not isinstance(template, str):
        return template
    whole = _FIELD.fullmatch(template)
    if whole:
        return _reach(record, whole.group(1))
    return _FIELD.sub(lambda found: str(_reach(record, found.group(1))), template)


def fields(template: Any) -> List[str]:
    """The record's fields a template takes."""
    if isinstance(template, dict):
        return [name for value in template.values() for name in fields(value)]
    if isinstance(template, list):
        return [name for value in template for name in fields(value)]
    return _FIELD.findall(template) if isinstance(template, str) else []


def waiting(rule: DueRule, snapshot: Dict[str, Any]) -> List[Tuple[Any, Dict[str, Any], Dict[str, Any]]]:
    """The records of the rule that are waiting and whose time is not before
    the App's clock, each as (its time, the record, its event), in order of
    time. A record without a readable time, or without a field its event
    takes, is not among them."""
    records = (snapshot.get("data") or {}).get(rule.each)
    if isinstance(records, dict):
        records = list(records.values())
    now = instant(snapshot["virtual_now"])
    found = []
    for record in records if isinstance(records, list) else []:
        if not isinstance(record, dict) or any(record.get(name) != value for name, value in rule.when):
            continue
        try:
            when = instant(record.get(rule.at))
            event = {"event_id": fill(rule.event_id, record), "at": record[rule.at], "operation": rule.operation,
                     "payload": fill(rule.payload, record)}
        except (Missing, TypeError, ValueError):
            continue
        if when < now or not isinstance(event["event_id"], str) or len(event["event_id"]) > MAX_EVENT_ID:
            continue
        found.append((when, record, event))
    return sorted(found, key=lambda item: (item[0], item[2]["event_id"]))


def read_due(raw: Any, apps: Sequence[str], where: str, problems: List[str]) -> List[DueRule]:
    from pale_runner.timeline import IF_REJECTED, _skip_on  # the same words as on an event

    if raw is None:
        return []
    if not isinstance(raw, list):
        problems.append(f"{where}: '{KEY}' is a list")
        return []
    rules: List[DueRule] = []
    for index, item in enumerate(raw):
        here = f"{where}: {KEY}[{index}]"
        if not isinstance(item, dict):
            problems.append(f"{here}: expected a mapping")
            continue
        unknown = sorted(set(item) - {"app", "each", "when", "at", "event", "event_id", IF_REJECTED})
        if unknown:
            problems.append(f"{here}: unknown keys {unknown}")
        missing = [key for key in ("app", "each", "at", "event") if key not in item]
        if missing:
            problems.append(f"{here}: missing {missing}")
            continue
        event = item["event"]
        if not all(isinstance(item[key], str) and item[key].strip() for key in ("app", "each", "at")):
            problems.append(f"{here}: 'app', 'each' and 'at' are names: the App, the collection in its data, and "
                            "the field with a record's time")
            continue
        if not isinstance(event, dict) or not isinstance(event.get("operation"), str) \
                or not isinstance(event.get("payload"), dict) or set(event) - {"app", "operation", "payload"}:
            problems.append(f"{here}: 'event' has an 'operation' (text), a 'payload' (a mapping) and, when it is "
                            "applied to another App than the records are in, an 'app'")
            continue
        target = event.get("app", item["app"])
        for name in {item["app"], target}:
            if name not in apps:
                problems.append(f"{here}: App '{name}' is not an App of the task")
        when = item.get("when", {})
        if not isinstance(when, dict):
            problems.append(f"{here}: 'when' is a mapping of the fields a waiting record has")
            continue
        ident = item.get("event_id", DEFAULT_ID)
        if not isinstance(ident, str) or not fields(ident):
            problems.append(f"{here}: 'event_id' takes a field of the record, as in '{DEFAULT_ID}', so that each "
                            "record has an event of its own")
            continue
        skip = _skip_on(item[IF_REJECTED], here, problems) if IF_REJECTED in item else None
        rules.append(DueRule(app=item["app"], each=item["each"], at=item["at"], when=tuple(sorted(when.items())),
                             to=target, operation=event["operation"], payload=event["payload"], event_id=ident,
                             skip_if_refused=skip))
    return rules
