"""The world side of a task: what is loaded into the Apps, and what happens when.

Read from two places in the task directory:

- `context/apps/<app-id>.json`: what Infra gives one App through
  `env.load_seed`, in the runtime's own shape: `data`, and optionally
  `binding`, `policies` and `bundle`. One file per App the task runs with.
- `context/timeline.yaml`: the sessions (also read by the user simulator),
  an optional `start`, and `events`. An event is one of two things. With
  `app`, it is the runtime's event envelope (`event_id`, `at`, `operation`,
  `payload`), which Infra applies to that App. With `publisher`, it is a
  message (`event_id`, `at`, `message`) that another App publishes through the
  runtime's Messaging module, which finds the receiving App itself.
- `context/messaging.json`, only for tasks with such messages: the publishers
  of this run and whom each may send to, as the `publishers` list of the
  runtime's Messaging configuration.

The timeline may also say what happens because of what the agent did: an
event with `only_if` or `unless`, and `reactions`, which is how another person
answers the agent (see reactions.py).

The scheduler moves the Apps along this timeline. In this version a session
takes place at one instant: time moves between sessions, not inside one. An
event is applied when the timeline reaches a session at or after the event's
time, so the agent sees it from that session on.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

import yaml

from pale_user.interfaces import EnvironmentView
from pale_user.schema import FormatError, UserTask

from pale_runner.reactions import Condition, Reaction, Reactor, read_conditions, read_reactions
from pale_runner.world import World, instant

TIMELINE = "context/timeline.yaml"
APPS_DIR = "context/apps"
MESSAGING = "context/messaging.json"
PUBLISHER_KEYS = ("app_id", "account_id", "owner_person_id", "package_root", "contribution_ref", "allowed_recipients")


@dataclass(frozen=True)
class WorldEvent:
    app: str
    event: Dict[str, Any]  # {event_id, at, operation, payload}
    index: int  # position in the file; orders events at the same instant
    # It happens only if the agent has made each of these calls by its time,
    # and only if it has made none of those (reactions.py).
    only_if: Tuple[Condition, ...] = ()
    unless: Tuple[Condition, ...] = ()
    reaction: bool = False  # set off by a call of the agent, not written with a time

    @property
    def at(self) -> str:
        return self.event["at"]

    @property
    def event_id(self) -> str:
        return self.event["event_id"]

    @property
    def what(self) -> str:
        return f"{self.app}, {self.event['operation']}"


@dataclass(frozen=True)
class Delivery:
    """A message another App publishes through Messaging at a time on the timeline."""

    publisher: str
    event_id: str  # also the request id of the publish, so a retry is the same request
    at: str
    message: Dict[str, Any]  # the CloudEvents envelope of the receiving App's contract
    index: int

    @property
    def what(self) -> str:
        return f"published by {self.publisher} through Messaging"


Timed = Union[WorldEvent, Delivery]


class UserView(EnvironmentView):
    """The user's own Apps, as the simulated user may see them.

    The user simulator takes from this only what the task's author said the
    person sees (`pale_user.seen`). What arrives is what the timeline's events
    brought, never what the agent did; an App's data is what Core holds for it
    at the moment of the look.
    """

    def __init__(self, world: World) -> None:
        self.world = world
        self._arrived: List[Dict[str, Any]] = []

    def arrived(self, events: List[Timed]) -> None:
        """Called by the runner with the events it has just applied."""
        for event in events:
            if isinstance(event, Delivery):
                message = event.message
                self._arrived.append({"app": None, "at": event.at, "operation": f"message from {event.publisher}",
                                      "payload": message.get("data", message)})
            else:
                self._arrived.append({"app": event.app, "at": event.at, "operation": event.event.get("operation"),
                                      "payload": event.event.get("payload")})

    def arrivals(self) -> List[Dict[str, Any]]:
        found, self._arrived = self._arrived, []
        return found

    def data(self, app: str) -> Optional[Dict[str, Any]]:
        if app not in self.world.apps:
            return None
        return self.world.snapshot(app)["snapshot"].get("data")


def look_problems(task: UserTask, view: EnvironmentView) -> List[str]:
    """Looks of the task's user that find no such list in the App's data."""
    out = []
    for look in task.looks:
        data = view.data(look.app)
        if data is None:
            out.append(f"history.yaml look '{look.id}': the task does not run with the App '{look.app}'")
        elif not isinstance(data.get(look.collection), (list, dict)):
            lists = ", ".join(sorted(key for key, value in data.items() if isinstance(value, (list, dict))))
            out.append(f"history.yaml look '{look.id}': the data of '{look.app}' has no list '{look.collection}' "
                       f"(it has: {lists or 'none'})")
    return out


@dataclass
class WorldSpec:
    apps: Dict[str, Dict[str, Any]]  # app id -> what env.load_seed is given
    start: str  # the time every App starts at
    events: List[Timed] = field(default_factory=list)
    publishers: List[Dict[str, Any]] = field(default_factory=list)  # Messaging's `publishers`
    reactions: List[Reaction] = field(default_factory=list)


# The form Core's date-time check accepts: date, "T", time with seconds, offset.
_TIMESTAMP = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})$")


def _when(text: Any, where: str, problems: List[str]) -> Optional[Any]:
    if not isinstance(text, str):
        problems.append(f"{where}: the time must be written in quotes, as text; got {text!r}")
        return None
    if not _TIMESTAMP.match(text.strip()):
        problems.append(
            f"{where}: needs a timestamp like 2026-11-15T09:10:00-08:00, with seconds and a UTC offset; got {text!r}"
        )
        return None
    try:
        return instant(text)
    except ValueError:
        problems.append(f"{where}: {text!r} is not a real date and time")
        return None


def _publishers(path: Path, problems: List[str]) -> List[Dict[str, Any]]:
    """The publishers of the run. Their shape is Messaging's own, and Messaging
    checks it when it starts; here only what the runner itself relies on."""
    if not path.exists():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        problems.append(f"{path}: cannot be read as JSON ({exc.__class__.__name__})")
        return []
    listed = raw.get("publishers") if isinstance(raw, dict) else None
    if not isinstance(listed, list) or not listed or set(raw) != {"publishers"}:
        problems.append(f"{path}: expected an object with only 'publishers', a list with at least one entry")
        return []
    out = []
    for index, item in enumerate(listed):
        where = f"{path}: publishers[{index}]"
        if not isinstance(item, dict) or set(item) != set(PUBLISHER_KEYS):
            problems.append(f"{where}: expected exactly the keys {list(PUBLISHER_KEYS)}")
            continue
        if item["app_id"] in {p["app_id"] for p in out}:
            problems.append(f"{where}: publisher '{item['app_id']}' is listed twice")
            continue
        out.append(item)
    return out


def load_world(root: Any, task: UserTask) -> WorldSpec:
    """Read and check the world side of the task at `root`."""
    root = Path(root)
    problems: List[str] = []

    apps: Dict[str, Dict[str, Any]] = {}
    apps_dir = root / APPS_DIR
    for path in sorted(apps_dir.glob("*.json")) if apps_dir.is_dir() else []:
        try:
            load = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            problems.append(f"{path}: cannot be read as JSON ({exc.__class__.__name__})")
            continue
        if not isinstance(load, dict) or not isinstance(load.get("data"), dict):
            problems.append(f"{path}: expected an object with 'data' (and optionally 'binding', 'policies', 'bundle')")
            continue
        unknown = sorted(set(load) - {"data", "binding", "policies", "bundle"})
        if unknown:
            problems.append(f"{path}: unknown keys {unknown}")
        apps[path.stem] = load
    if not apps:
        problems.append(f"{apps_dir}: no App data found; the task needs one <app-id>.json per App")
    elif task.apps is not None and set(task.apps) != set(apps):
        problems.append(
            f"{apps_dir}: has data for {sorted(apps)}, but task.toml declares the Apps {sorted(task.apps)}"
        )

    publishers = _publishers(root / MESSAGING, problems)

    path = root / TIMELINE
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise FormatError(problems + [f"{path}: cannot be read ({exc.__class__.__name__})"]) from exc
    if not isinstance(raw, dict):
        raise FormatError(problems + [f"{path}: expected a mapping"])

    session_times = []
    previous = None
    for name, info in task.sessions.items():
        if not info.at:
            problems.append(f"{path}: session '{name}' has no 'at'; the runner needs a time for every session")
            continue
        when = _when(info.at, f"{path}: session '{name}'", problems)
        if when is None:
            continue
        if previous is not None and when < previous:
            problems.append(f"{path}: session '{name}' is earlier than the session before it")
        previous = when
        session_times.append(when)

    events: List[Timed] = []
    seen = set()
    listed = raw.get("events") or []
    if not isinstance(listed, list):
        problems.append(f"{path}: 'events' is a list")
        listed = []
    for index, item in enumerate(listed):
        where = f"{path}: events[{index}]"
        if not isinstance(item, dict):
            problems.append(f"{where}: expected a mapping")
            continue
        if ("app" in item) == ("publisher" in item):
            problems.append(f"{where}: needs either 'app' (an event Infra applies) or 'publisher' (a message through Messaging)")
            continue
        published = "publisher" in item
        keys = ("publisher", "event_id", "at", "message") if published else ("app", "event_id", "at", "operation", "payload")
        missing = [key for key in keys if key not in item]
        if missing:
            problems.append(f"{where}: missing {missing}")
            continue
        # A message through Messaging is published by another App's own module,
        # which the runner does not hold back; only an event Infra applies can be conditional.
        conditional = () if published else ("only_if", "unless")
        unknown = sorted(set(item) - set(keys) - set(conditional))
        if unknown:
            problems.append(f"{where}: unknown keys {unknown}")
        for key in keys[:2] + (() if published else ("operation",)):
            if not isinstance(item[key], str) or not item[key].strip():
                problems.append(f"{where}: '{key}' must be text")
        if published and item["publisher"] not in {p.get("app_id") for p in publishers}:
            problems.append(f"{where}: publisher '{item['publisher']}' is not listed in {MESSAGING}")
        if not published and item["app"] not in apps:
            problems.append(f"{where}: App '{item['app']}' has no file under {APPS_DIR}")
        if item["event_id"] in seen:
            problems.append(f"{where}: event_id '{item['event_id']}' is used twice")
        seen.add(item["event_id"])
        body = "message" if published else "payload"
        if not isinstance(item[body], dict):
            problems.append(f"{where}: '{body}' is a mapping")
        if _when(item["at"], where, problems) is None:
            continue
        if published:
            events.append(Delivery(publisher=item["publisher"], event_id=item["event_id"], at=item["at"],
                                   message=item["message"], index=index))
        else:
            events.append(WorldEvent(
                app=item["app"], index=index,
                event={key: item[key] for key in ("event_id", "at", "operation", "payload")},
                only_if=read_conditions(item["only_if"], f"{where}: only_if", list(task.sessions), problems)
                if "only_if" in item else (),
                unless=read_conditions(item["unless"], f"{where}: unless", list(task.sessions), problems)
                if "unless" in item else (),
            ))
    reactions = read_reactions(raw.get("reactions"), list(apps), list(task.sessions),
                               [ident for ident in seen if isinstance(ident, str)], str(path), problems)

    start = raw.get("start")
    if start is not None:
        begin = _when(start, f"{path}: start", problems)
    else:
        # Not stated: the earliest thing on the timeline.
        candidates = [(t, None) for t in session_times] + [(instant(e.at), e.at) for e in events]
        begin = min((t for t, _ in candidates), default=None)
        first = next(iter(task.sessions.values()), None)
        start = next((text for t, text in candidates if t == begin and text), first.at if first else None)
    if begin is not None:
        for event in events:
            if instant(event.at) < begin:
                problems.append(f"{path}: event '{event.event_id}' at {event.at} is before the start {start}")
        if session_times and session_times[0] < begin:
            problems.append(f"{path}: the first session is before the start {start}")
    if session_times:
        for event in events:
            if instant(event.at) > session_times[-1]:
                problems.append(
                    f"{path}: event '{event.event_id}' at {event.at} is after the last session; "
                    "no session would see it"
                )
    if problems:
        raise FormatError(problems)
    return WorldSpec(apps=apps, start=start, events=events, publishers=publishers, reactions=reactions)


class Scheduler:
    """Moves the Apps along the timeline, in the order the runtime requires:
    events that are due first, oldest first, then every App to the target time.

    A message through Messaging is applied at the receiving App's clock, not at
    a time of its own, so every App is first brought to the message's time."""

    def __init__(self, world: World, events: List[Timed], reactor: Optional[Reactor] = None) -> None:
        self.world = world
        self._pending = sorted(events, key=lambda e: (instant(e.at), e.index))
        self.applied: List[str] = []
        # What the agent has done, for events that depend on it.
        self.reactor = reactor or Reactor()
        self.left_out: List[Dict[str, str]] = []  # events whose condition did not hold at their time

    def pending(self) -> List[Timed]:
        return list(self._pending)

    def next_at(self) -> Optional[str]:
        """The time of the next event that is waiting, if any."""
        return self._pending[0].at if self._pending else None

    def add(self, app: str, event: Dict[str, Any]) -> WorldEvent:
        """Put an event a reaction set off on the timeline, at its own time."""
        added = WorldEvent(app=app, event=event, index=len(self.applied) + len(self._pending) + 10_000, reaction=True)
        self._pending = sorted(self._pending + [added], key=lambda e: (instant(e.at), e.index))
        return added

    def goto(self, to: str, label: str) -> List[Timed]:
        """Bring the world to the instant `to`. Returns the events applied.

        The caller has paused the agent and the user. If anything fails, an
        exception leaves the remaining events pending and the run must stop:
        a missed boundary cannot be repaired by moving time back.
        """
        target = instant(to)
        done: List[Timed] = []
        while self._pending and instant(self._pending[0].at) <= target:
            event = self._pending[0]
            why = "" if isinstance(event, Delivery) else self.reactor.holds_back(event.only_if, event.unless)
            if why:
                # Its time has come and its condition does not hold: it does not happen.
                self._pending.pop(0)
                self.left_out.append({"event_id": event.event_id, "at": event.at, "why": why})
                continue
            if isinstance(event, Delivery):
                self.world.advance_all(event.at, f"{label}:{event.event_id}")
                self.world.publish(event.publisher, event.event_id, event.message)
            else:
                self.world.apply_event(event.app, event.event)
            self._pending.pop(0)
            self.applied.append(event.event_id)
            done.append(event)
        self.world.advance_all(to, label)
        return done
