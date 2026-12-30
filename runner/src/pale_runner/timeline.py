"""The world side of a task: what is loaded into the Apps, and what happens when.

Read from these places in the task directory (the draft layout; a LifePack
task has the same things where pale_user/layout.py says):

- `context/apps/<app-id>.json`: what Infra gives one App through
  `env.load_seed`, in the runtime's own shape: `data`, and optionally
  `binding`, `policies` and `bundle`. One file per App the task runs with.
  In LifePack, `environment/workspace/meta.json` names each App's seed
  (`data`, `binding`, `bundle`) and `context/permissions.yaml` its `policies`.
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
answers the agent, and `interjections`, what the user writes while the agent
is at work (see reactions.py). With `wakeups` the agent may ask to be
woken later, which adds a session while the task runs (see wakeups.py).
`changes` give a later session another opening or goal, `end` ends the
task early, and a session with `only_if`, `unless` or `optional` may be left
out, each on a condition (see course.py). With `event_script` a script
of the task's own says, before each session, which events follow from what
the Apps hold (see event_script.py).

The scheduler moves the Apps along this timeline. In this version a session
takes place at one instant: time moves between sessions, not inside one. An
event is applied when the timeline reaches a session at or after the event's
time, so the agent sees it from that session on.
"""

from __future__ import annotations

import base64
import copy
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

import yaml

from pale_user.interfaces import EnvironmentView
from pale_user.layout import Layout, read_yaml
from pale_user.schema import FormatError, UserTask

from pale_runner.course import Change, Ending, Gate, read_changes, read_endings, read_gates
from pale_runner.due import KEY as DUE, DueRule, read_due, waiting
from pale_runner.event_script import KEY as EVENT_SCRIPT, EventScript, read_event_script
from pale_runner.event_script import _ID as NAME_PATTERN
from pale_runner.screen import KEY as SCREEN, ScreenRules, read_screen
from pale_runner.served import KEY as SERVED, Served, read_served
from pale_runner.reactions import (Condition, Interjection, Reaction, Reactor, check_follows, read_conditions,
                                   read_interjections, read_reactions)
from pale_runner.arrivals import ObservationRules, read_observe
from pale_runner.wakeups import WakeupRules, read_wakeups
from pale_runner.world import NOT_THE_APPS_REFUSAL, World, instant

TIMELINE = "context/timeline.yaml"
IF_REJECTED, SKIP = "if_rejected", "skip"  # an event's own word for what happens when the App refuses it
NAME = "id"  # an event's second name, which the task's script and verifier are told in place of its event_id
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
    # `if_rejected: skip`: when the App refuses the event, it has not happened and the run goes on.
    # None: a refused event stops the run. (): any refusal of the App's own. Else the statuses named.
    skip_if_refused: Optional[Tuple[str, ...]] = None
    # `id`: what the task's script and its verifier know the event by, where that is not its event_id.
    name: Optional[str] = None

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

    def __init__(self, world: World, reactor: Optional[Reactor] = None) -> None:
        self.world, self.reactor = world, reactor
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

    def calls(self) -> List[Dict[str, Any]]:
        return [{"session": call["session"], "seq": call["seq"], "at": call["at"].isoformat(), "tool": call["tool"],
                 "arguments": copy.deepcopy(call["arguments"]), "result": copy.deepcopy(call["result"])}
                for call in (self.reactor.calls if self.reactor else ())]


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
    wakeups: Optional[WakeupRules] = None  # whether, and how, the agent may set itself wake-ups
    interjections: List[Interjection] = field(default_factory=list)  # what the user writes while the agent works
    changes: List[Change] = field(default_factory=list)  # a later session's opening or goal, on a condition
    endings: List[Ending] = field(default_factory=list)  # when the task ends before its last session
    gates: List[Gate] = field(default_factory=list)  # the sessions that may be left out
    # What falls due in an App as time passes, and the event the runner applies for it (due.py).
    due: List[DueRule] = field(default_factory=list)
    # The task's own script, asked before every session which events follow
    # from where the Apps stand (event_script.py).
    event_script: Optional[EventScript] = None
    # What meta.json says of the starting state: `snapshot` (its id) and, per
    # App, the `version` its seed is written for and its `account`. The draft
    # layout has none of it; it does not change what is run, so two layouts
    # of one task are still equal.
    workspace: Dict[str, Any] = field(default_factory=dict, compare=False)
    observation: Optional[ObservationRules] = None
    # The Apps that have a window on the agent's screen, and whether it has their tools beside (screen.py).
    screen: Optional[ScreenRules] = None
    # The Apps that are services reached at an address, and where (served.py). The others are the runtime's.
    served: Dict[str, Served] = field(default_factory=dict)

    def conditions(self) -> List[Tuple[str, Condition]]:
        """Every condition on a call of the agent, with where it is written."""
        return _conditions(self.events, self.reactions, self.interjections, self.changes, self.endings, self.gates)


def _conditions(events: Sequence[Any], reactions: Sequence[Reaction], interjections: Sequence[Interjection],
                changes: Sequence[Change] = (), endings: Sequence[Ending] = (),
                gates: Sequence[Gate] = ()) -> List[Tuple[str, Condition]]:
    return ([(f"event '{event.event_id}'", condition) for event in events if isinstance(event, WorldEvent)
             for condition in event.only_if + event.unless]
            + [(f"reaction '{reaction.id}'", reaction.to) for reaction in reactions]
            + [(f"reaction '{reaction.id}'", condition) for reaction in reactions
               for condition in reaction.only_if + reaction.unless]
            + [(f"interjection '{found.id}'", found.to) for found in interjections]
            + [(f"change '{change.id}'", condition) for change in changes
               for condition in change.only_if + change.unless]
            + [(f"end '{ending.id}'", condition) for ending in endings
               for condition in ending.only_if + ending.unless]
            + [(f"session '{gate.session}'", condition) for gate in gates
               for condition in gate.only_if + gate.unless])


# The form Core's date-time check accepts: date, "T", time with seconds, offset.
_TIMESTAMP = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})$")


def _skip_on(written: Any, where: str, problems: List[str]) -> Optional[Tuple[str, ...]]:
    """`if_rejected: skip`, or `if_rejected: {skip: [status, ...]}` for the
    App's refusals named and no other."""
    if written == SKIP:
        return ()
    named = written.get(SKIP) if isinstance(written, dict) and set(written) == {SKIP} else None
    if isinstance(named, list) and named and all(isinstance(status, str) and status for status in named):
        wrong = sorted(set(named) & (NOT_THE_APPS_REFUSAL | {"committed"}))
        if not wrong:
            return tuple(named)
        problems.append(f"{where}: '{IF_REJECTED}' cannot skip {wrong}: with these Core says that the event or the "
                        "run is not in order, not that the App refuses what the event is about")
        return None
    problems.append(f"{where}: '{IF_REJECTED}' is '{SKIP}' (the event has not happened when the App refuses it), "
                    f"or {{{SKIP}: [status, ...]}} for the App's refusals named and no other; left out, a refused "
                    "event stops the run")
    return None


def _when(text: Any, where: str, problems: List[str]) -> Optional[Any]:
    if not isinstance(text, str):
        problems.append(f"{where}: the time must be a timestamp, as text; got {text!r}")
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


def _read_json(path: Path, problems: List[str]) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        problems.append(f"{path}: cannot be read as JSON ({exc.__class__.__name__})")
        return None


def _draft_apps(layout: Layout, problems: List[str]) -> Dict[str, Dict[str, Any]]:
    """`context/apps/<app>.json`: each App's `data`, and optionally `binding`,
    `policies` and `bundle`, as `env.load_seed` takes them."""
    apps: Dict[str, Dict[str, Any]] = {}
    apps_dir = layout.path("apps")
    for path in sorted(apps_dir.glob("*.json")) if apps_dir.is_dir() else []:
        load = _read_json(path, problems)
        if load is None:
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
    return apps


WORKSPACE_SCHEMA = "pale.workspace-meta/0.1"
EARLIER_WORKSPACE_SCHEMA = "pale.workspace/0.1"  # this repository's own first form, read no longer
SNAPSHOT_ID = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
PERMISSIONS_SCHEMA = "pale.permissions/0.1"
INITIAL = "initial"  # the one start this runner can make: from the task's own seeds
AGENT_DIR = "agent"  # environment/workspace/agent/: what the agent starts with (memory.py)
# An App's folder in environment/workspace/ holds the App's own task data, as
# the environment's Apps ship theirs (examples/task-data/ of each App): the
# three parts of what env.load_seed takes, one file each, with nothing of this
# runner's around them. An App with files' contents also has its asset
# package, which becomes the fourth part, `bundle`.
SEED_FILE, BINDING_FILE, POLICIES_FILE = "seed.json", "binding.json", "policies.json"
CATALOG_FILE, DATASET_FILE, ASSETS_DIR = "catalog.json", "dataset.json", "assets"
_APP_FOLDER = {SEED_FILE, BINDING_FILE, POLICIES_FILE, CATALOG_FILE, DATASET_FILE, ASSETS_DIR}
_META_KEYS = {"schema", "snapshot_id", "start_kind", "simulated_time", "timezone", "runtime", "apps", "agent_state",
              "restore"}
# What permissions.yaml may say besides where each App's policies are. They
# are for people and for the project to give a meaning; this runner reads none.
_PERMISSION_NOTES = ("principal", "system_instructions", "standing_permissions", "confirmation_required", "changes")


def asset_bundle(folder: Path, problems: List[str]) -> Optional[Dict[str, Any]]:
    """The `bundle` env.load_seed takes, made from an App's asset package in
    `folder` as the runtime's own assets.fromPackage makes it: the dataset,
    the catalog, and each ready asset's bytes in base64 under its id. A file
    is taken only from the package's assets/ folder."""
    catalog = _read_json(folder / CATALOG_FILE, problems)
    if not (folder / DATASET_FILE).is_file():
        problems.append(f"{folder / DATASET_FILE}: not found; an asset package is {CATALOG_FILE}, {DATASET_FILE} "
                        f"and {ASSETS_DIR}/")
        return None
    dataset = _read_json(folder / DATASET_FILE, problems)
    if catalog is None or dataset is None:
        return None
    assets = catalog.get("assets") if isinstance(catalog, dict) else None
    if not isinstance(assets, list) or not all(isinstance(asset, dict) for asset in assets):
        problems.append(f"{folder / CATALOG_FILE}: expected an object with 'assets', a list of asset descriptors")
        return None
    allowed = (folder / ASSETS_DIR).resolve()
    blobs: Dict[str, str] = {}
    for asset in assets:
        ident, storage = asset.get("asset_id"), asset.get("storage")
        where = f"{folder / CATALOG_FILE}: asset '{ident}'"
        if (asset.get("availability") or {}).get("status") != "ready":
            continue
        if not isinstance(ident, str) or not isinstance(storage, dict):
            problems.append(f"{where}: needs an 'asset_id' and a 'storage'")
        elif storage.get("adapter") == "storage.inline":
            blobs[ident] = storage.get("inline_base64")
        elif storage.get("adapter") == "storage.file":
            path = (folder / str(storage.get("path"))).resolve()
            if allowed not in path.parents or not path.is_file():
                problems.append(f"{where}: its file '{storage.get('path')}' is not a file under {folder / ASSETS_DIR}")
            else:
                blobs[ident] = base64.b64encode(path.read_bytes()).decode("ascii")
        else:
            problems.append(f"{where}: storage adapter {storage.get('adapter')!r} is not one the runtime has")
    return {"dataset": dataset, "catalog": catalog, "blobs": blobs}


def _app_folder(folder: Path, problems: List[str]) -> Optional[Dict[str, Any]]:
    """One App's task data, as env.load_seed is given it: `data` from
    seed.json, and `binding`, `policies` and `bundle` where their files are."""
    if not (folder / SEED_FILE).is_file():
        problems.append(f"{folder / SEED_FILE}: not found; it is the App's seed data")
        return None
    load: Dict[str, Any] = {}
    for key, name in (("data", SEED_FILE), ("binding", BINDING_FILE), ("policies", POLICIES_FILE)):
        if (folder / name).is_file():
            value = _read_json(folder / name, problems)
            if value is None:
                continue
            if not isinstance(value, dict):
                problems.append(f"{folder / name}: expected an object")
                continue
            load[key] = value
    if isinstance(load.get("data", {}).get("data"), dict) and "account_id" not in load["data"]:
        problems.append(f"{folder / SEED_FILE}: this is the App's seed data and nothing around it; 'binding' is "
                        f"{BINDING_FILE} and a bundle is {CATALOG_FILE}, {DATASET_FILE} and {ASSETS_DIR}/")
    if (folder / CATALOG_FILE).is_file():
        bundle = asset_bundle(folder, problems)
        if bundle is not None:
            load["bundle"] = bundle
    elif (folder / DATASET_FILE).exists() or (folder / ASSETS_DIR).exists():
        problems.append(f"{folder}: {DATASET_FILE} and {ASSETS_DIR}/ belong to an asset package, which needs {CATALOG_FILE}")
    unknown = sorted(entry.name for entry in folder.iterdir() if entry.name not in _APP_FOLDER)
    if unknown:
        problems.append(f"{folder}: {unknown} are not read; an App's folder holds {SEED_FILE}, {BINDING_FILE}, "
                        f"{POLICIES_FILE} and, for files' contents, {CATALOG_FILE}, {DATASET_FILE} and {ASSETS_DIR}/")
    return load if "data" in load else None


def _lifepack_apps(layout: Layout, problems: List[str],
                   workspace_info: Optional[Dict[str, Any]] = None) -> Tuple[Dict[str, Dict[str, Any]], Optional[str]]:
    """LifePack: `environment/workspace/meta.json` names the starting state
    and each App with its folder, and each folder holds the App's own task
    data (see SEED_FILE). `context/permissions.yaml` says where each App's
    policies are. Returns the Apps as `env.load_seed` is given them, and
    meta.json's `simulated_time` when it states one. What meta.json says of
    the starting state (`snapshot_id`, and each App's `version` and
    `account_id`) goes into `workspace_info`."""
    info = workspace_info if workspace_info is not None else {}
    info.update(snapshot=None, versions={}, accounts={})
    workspace, meta_path = layout.path("workspace"), layout.path("meta")
    meta = _read_json(meta_path, problems) if meta_path.is_file() else None
    if meta is None:
        if not meta_path.is_file():
            problems.append(f"{meta_path}: not found; it names the task's Apps and their folders")
        return {}, None
    if not isinstance(meta, dict):
        problems.append(f"{meta_path}: expected an object with 'schema', 'start_kind' and 'apps'")
        return {}, None
    if meta.get("schema") == EARLIER_WORKSPACE_SCHEMA:
        problems.append(f"{meta_path}: this is {EARLIER_WORKSPACE_SCHEMA}, the form this repository had first. The "
                        f"Apps' data is now each App's own task data ({SEED_FILE}, {BINDING_FILE}, {POLICIES_FILE}) "
                        f"under {WORKSPACE_SCHEMA}; docs/lifepack.md has the form")
        return {}, None
    if meta.get("schema") != WORKSPACE_SCHEMA:
        problems.append(f"{meta_path}: 'schema' must be {WORKSPACE_SCHEMA}")
    unknown = sorted(set(meta) - _META_KEYS)
    if unknown:
        problems.append(f"{meta_path}: unknown keys {unknown}")
    if meta.get("start_kind") != INITIAL:
        problems.append(f"{meta_path}: 'start_kind' must be '{INITIAL}'. A checkpoint start needs App state, clock, "
                        "event cursor, user and agent state restored together, and Core has no operation that "
                        "restores a snapshot; this runner starts every run from the task's seeds")
    snapshot = meta.get("snapshot_id")
    if snapshot is not None and (not isinstance(snapshot, str) or not SNAPSHOT_ID.match(snapshot)):
        problems.append(f"{meta_path}: 'snapshot_id' is the id of the starting state: lowercase letters, digits, "
                        "'-', '_' and '.'")
    elif snapshot is not None:
        info["snapshot"] = snapshot
    for key in ("timezone", "restore"):
        if meta.get(key) is not None and not isinstance(meta[key], str):
            problems.append(f"{meta_path}: '{key}' is a text")
    if meta.get("runtime") is not None and not isinstance(meta["runtime"], dict):
        problems.append(f"{meta_path}: 'runtime' is a mapping (the release, Core's API, the registry)")
    listed = meta.get("apps")
    apps: Dict[str, Dict[str, Any]] = {}
    folders: Dict[str, Path] = {}  # App id -> its folder
    if not isinstance(listed, list) or not listed:
        problems.append(f"{meta_path}: 'apps' is a list with one entry for each App: "
                        '{"app_id": "<app>", "version": "<the App\'s version>", "account_id": "<account>"}')
        listed = []
    root = workspace.resolve()
    for index, entry in enumerate(listed):
        where = f"{meta_path}: apps[{index}]"
        if not isinstance(entry, dict) or not isinstance(entry.get("app_id"), str) or not entry["app_id"].strip() \
                or set(entry) - {"app_id", "version", "account_id", "dir"}:
            problems.append(f"{where}: expected {{\"app_id\": \"<app>\"}}, and optionally 'version', 'account_id' "
                            "and 'dir' (the App's folder when it is not named after the App)")
            continue
        app = entry["app_id"].strip()
        where = f"{meta_path}: apps.{app}"
        if app in folders:
            problems.append(f"{where}: listed twice")
            continue
        for key in ("version", "account_id", "dir"):
            if key in entry and (not isinstance(entry[key], str) or not entry[key].strip()):
                problems.append(f"{where}: '{key}' is a text")
        if isinstance(entry.get("version"), str) and entry["version"].strip():
            info["versions"][app] = entry["version"].strip()
        name = entry["dir"] if isinstance(entry.get("dir"), str) and entry["dir"].strip() else app
        folder = workspace / name
        folders[app] = folder
        if root not in folder.resolve().parents:
            problems.append(f"{where}: its folder '{name}' is not under environment/workspace")
            continue
        if not folder.is_dir():
            problems.append(f"{where}: its folder '{name}' is not found in environment/workspace")
            continue
        load = _app_folder(folder, problems)
        if load is None:
            continue
        apps[app] = load
        account = entry.get("account_id")
        if isinstance(account, str) and account.strip():
            if load["data"].get("account_id") != account:
                problems.append(f"{where}: 'account_id' is {account}, and the seed's data is of the account "
                                f"{load['data'].get('account_id')}")
            else:
                info["accounts"][app] = account
    named = {folder.name for folder in folders.values()}
    for folder in sorted(p.name for p in workspace.iterdir() if p.is_dir()) if workspace.is_dir() else []:
        if folder not in named and folder != AGENT_DIR:
            problems.append(f"{workspace}/{folder}: not an App of meta.json (or '{AGENT_DIR}')")

    path = layout.path("permissions")
    if path.is_file():
        try:
            raw = read_yaml(path.read_text(encoding="utf-8")) or {}
        except (OSError, yaml.YAMLError) as exc:
            problems.append(f"{path}: cannot be read ({exc.__class__.__name__})")
            raw = {}
        if not isinstance(raw, dict):
            problems.append(f"{path}: expected a mapping with 'schema' and 'apps'")
            raw = {}
        if raw and raw.get("schema") != PERMISSIONS_SCHEMA:
            problems.append(f"{path}: 'schema' must be {PERMISSIONS_SCHEMA}")
        unknown = sorted(set(raw) - {"schema", "apps"} - set(_PERMISSION_NOTES))
        if unknown:
            problems.append(f"{path}: unknown keys {unknown}")
        given = raw.get("apps") or []
        if not isinstance(given, list):
            problems.append(f"{path}: 'apps' is a list with one entry for each App that has policies: "
                            '{"app": "<app>", "policies": "environment/workspace/<app>/policies.json"}')
            given = []
        said = set()
        for index, entry in enumerate(given):
            where = f"{path}: apps[{index}]"
            if not isinstance(entry, dict) or set(entry) != {"app", "policies"} \
                    or not all(isinstance(entry[key], str) for key in ("app", "policies")):
                problems.append(f"{where}: expected {{\"app\": \"<app>\", \"policies\": \"<the App's policies file>\"}}")
                continue
            app = entry["app"]
            said.add(app)
            if app not in folders:
                problems.append(f"{path}: apps.{app}: not an App of {meta_path.name}")
            elif (layout.root / entry["policies"]).resolve() != (folders[app] / POLICIES_FILE).resolve():
                problems.append(f"{path}: apps.{app}: 'policies' names {entry['policies']}; the App's policies are "
                                f"{(folders[app] / POLICIES_FILE).relative_to(layout.root)}")
            elif not (folders[app] / POLICIES_FILE).is_file():
                problems.append(f"{path}: apps.{app}: {entry['policies']} is not found")
        for app in sorted(set(apps) - said):
            if "policies" in apps[app]:
                problems.append(f"{path}: apps: no entry for {app}, which has {POLICIES_FILE}; what the agent may "
                                "do in an App is said here by naming that file")
    else:
        problems.append(f"{path}: not found; it says what the agent may do in each App (LifePack requires it)")
    now = meta.get("simulated_time")
    return apps, now if isinstance(now, str) else None


def load_world(root: Any, task: UserTask) -> WorldSpec:
    """Read and check the world side of the task at `root`, in either layout."""
    root = Path(root)
    layout = Layout.of(root)
    problems: List[str] = []

    virtual_now = None
    workspace_info: Dict[str, Any] = {}
    if layout.lifepack:
        apps, virtual_now = _lifepack_apps(layout, problems, workspace_info)
        where_apps = layout.name("meta")
    else:
        apps, where_apps = _draft_apps(layout, problems), layout.name("apps")
    if apps and task.apps is not None and set(task.apps) != set(apps):
        problems.append(f"{where_apps}: has data for {sorted(apps)}, but task.toml declares the Apps {sorted(task.apps)}")

    publishers = _publishers(layout.path("messaging"), problems)

    path = root / TIMELINE
    try:
        raw = read_yaml(path.read_text(encoding="utf-8")) or {}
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
    named: set = set()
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
        conditional = () if published else ("only_if", "unless", IF_REJECTED, NAME)
        unknown = sorted(set(item) - set(keys) - set(conditional))
        if unknown:
            problems.append(f"{where}: unknown keys {unknown}")
        for key in keys[:2] + (() if published else ("operation",)):
            if not isinstance(item[key], str) or not item[key].strip():
                problems.append(f"{where}: '{key}' must be text")
        if published and item["publisher"] not in {p.get("app_id") for p in publishers}:
            problems.append(f"{where}: publisher '{item['publisher']}' is not listed in {layout.name('messaging')}")
        if not published and item["app"] not in apps:
            problems.append(f"{where}: App '{item['app']}' is not an App of the task ({where_apps})")
        skip_on = _skip_on(item[IF_REJECTED], where, problems) if IF_REJECTED in item else None
        if item["event_id"] in seen:
            problems.append(f"{where}: event_id '{item['event_id']}' is used twice")
        seen.add(item["event_id"])
        if NAME in item:
            # A second name, for a task whose script or verifier knows its events by another than the App's.
            if not isinstance(item[NAME], str) or not NAME_PATTERN.match(item[NAME]):
                problems.append(f"{where}: '{NAME}' is a short name of letters, digits, '.', '_' and '-'")
            elif item[NAME] in named:
                problems.append(f"{where}: {NAME} '{item[NAME]}' is used twice")
            else:
                named.add(item[NAME])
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
                skip_if_refused=skip_on,
                name=item[NAME] if isinstance(item.get(NAME), str) and item[NAME] != item["event_id"] else None,
            ))
    reactions = read_reactions(raw.get("reactions"), list(apps), list(task.sessions),
                               [ident for ident in seen if isinstance(ident, str)], str(path), problems)
    interjections = read_interjections(
        raw.get("interjections"), list(task.sessions),
        [ident for ident in seen if isinstance(ident, str)] + [reaction.id for reaction in reactions], str(path), problems)
    taken = [ident for ident in seen if isinstance(ident, str)] + [r.id for r in reactions] + [i.id for i in interjections]
    if "changes" in raw:
        problems.append(f"{path}: 'changes' are in context/user/goals.json, under the session each one changes "
                        "(LifePack gives the goals their goal-change conditions)")
    goals_path = root / "context" / "user" / "goals.json"
    try:
        goals = json.loads(goals_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        goals = None  # load_task reports it
    changes = read_changes(goals, list(task.sessions), taken, str(goals_path), problems)
    endings = read_endings(raw.get("end"), list(task.sessions), taken + [c.id for c in changes], str(path), problems)
    event_script = read_event_script(root, raw.get(EVENT_SCRIPT), str(path), problems)
    due = read_due(raw.get(DUE), list(apps), str(path), problems)
    screen = read_screen(raw.get(SCREEN), list(apps), str(path), problems)
    served = read_served(raw.get(SERVED), list(apps), root, str(path), problems)
    for app in served:
        if screen is not None and app in screen.apps:
            problems.append(f"{path}: '{SCREEN}': App '{app}' is served at an address, and a served App has no window "
                            "on the agent's screen yet")
        if any(publisher.get("app_id") == app for publisher in publishers):
            problems.append(f"{path}: '{SERVED}': App '{app}' publishes through Messaging, which reaches the Apps of "
                            "the runtime's registry; a served App cannot be a publisher yet")
    gates = read_gates(raw.get("sessions"), list(task.sessions), raw.get(EVENT_SCRIPT) is not None, str(path), problems)
    check_follows([(f"{path}: {where}", condition)
                   for where, condition in _conditions(events, reactions, interjections, changes, endings, gates)],
                  reactions, problems)
    timers, observation = raw.get("wakeups"), None
    if isinstance(timers, dict) and "observe" in timers:
        timers = dict(timers)
        observation = read_observe(timers.pop("observe"), list(apps), task, str(path), problems)
        timers = timers or None  # observation alone grants no timer tools
    wakeups = read_wakeups(timers, task, str(path), problems)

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
    if virtual_now is not None:
        # meta.json may state the time the seeds are at; it is the timeline's start.
        stated = _when(virtual_now, f"{layout.name('meta')}: simulated_time", problems)
        if stated is not None and begin is not None and stated != begin:
            problems.append(f"{layout.name('meta')}: simulated_time {virtual_now} is not the timeline's start {start}")
    if problems:
        raise FormatError(problems)
    return WorldSpec(apps=apps, start=start, events=events, publishers=publishers, reactions=reactions,
                     wakeups=wakeups, interjections=interjections, changes=changes, endings=endings, gates=gates,
                     event_script=event_script, due=due, workspace=workspace_info, observation=observation,
                     screen=screen, served=served)


def version_problems(spec: WorldSpec, versions: Dict[str, Any]) -> List[str]:
    """Each App whose seed meta.json says is written for another version than
    the one the runtime's registry has (`versions`, app id -> version)."""
    return [f"environment/workspace/meta.json: apps.{app}: the seed is written for {app} {wanted}, and the "
            f"runtime's registry has {app} {(versions or {}).get(app)}"
            for app, wanted in sorted(((getattr(spec, "workspace", None) or {}).get("versions") or {}).items())
            if (versions or {}).get(app) != wanted]


class Scheduler:
    """Moves the Apps along the timeline, in the order the runtime requires:
    events that are due first, oldest first, then every App to the target time.

    A message through Messaging is applied at the receiving App's clock, not at
    a time of its own, so every App is first brought to the message's time."""

    def __init__(self, world: World, events: List[Timed], reactor: Optional[Reactor] = None,
                 due: Sequence[DueRule] = ()) -> None:
        self.world = world
        # What falls due in the Apps as time passes (due.py): looked for each time time is about to pass.
        self.due = list(due)
        self.from_due: List[Dict[str, Any]] = []  # the events made for it, and the record each is for
        self._made: set = set()  # their ids: a record is fired once
        self._pending = sorted(events, key=lambda e: (instant(e.at), e.index))
        self.applied: List[str] = []
        # The same, each with its App and time, for a task's event script.
        self.delivered: List[Dict[str, str]] = []
        # Events an App refused that the task lets it refuse (`if_rejected: skip`): they have not happened.
        self.skipped: List[Dict[str, Any]] = []
        self.from_script: List[Dict[str, str]] = []  # the events that script made, and before which session
        # event_id -> the name the task's script and verifier know the event by, where it has another: the
        # `id` the script returned it with, or the `id` the timeline gives it. They are told that name.
        self.known_as: Dict[str, str] = {event.event_id: event.name for event in events
                                         if isinstance(event, WorldEvent) and event.name}
        # What the agent has done, for events that depend on it.
        self.reactor = reactor or Reactor()
        self.left_out: List[Dict[str, str]] = []  # events whose condition did not hold at their time
        # Events with conditions that held, and what made each hold (Reactor.why_held).
        self.held: List[Dict[str, Any]] = []

    def pending(self) -> List[Timed]:
        return list(self._pending)

    def due_by(self, to: str) -> List[Timed]:
        """The events waiting whose time is at or before `to`."""
        return [event for event in self._pending if instant(event.at) <= instant(to)]

    def ask_script(self, script: EventScript, session: str, at: str, previous: Optional[Dict[str, str]], start: str,
                   said: List[Dict[str, Any]], of_session: Dict[str, str]) -> List[Dict[str, Any]]:
        """Before the session's time is reached: ask the task's script which
        events follow from where the Apps stand, and put them on the timeline
        (event_script.py). `said` is the conversation so far, `of_session`
        the session each applied event came before or happened in."""
        given = {
            **self._given(session, at, previous, start, said, of_session),
            "fixed": [{"id": self.known_as.get(event.event_id, event.event_id), "at": event.at,
                       "app": event.publisher if isinstance(event, Delivery) else event.app}
                      for event in self.due_by(at)],
        }
        used = self.applied + [event.event_id for event in self._pending] \
            + [left["event_id"] for left in self.left_out] + list(self.known_as.values())
        clocks = [snapshot["virtual_now"] for snapshot in given["apps"].values()]
        made = script.events(given, list(self.world.apps), used, not_before=max(clocks, key=instant) if clocks else None)
        for event in made:
            self.add(event["app"], event["event"], reaction=False)
            if event["id"] != event["event"]["event_id"]:
                self.known_as[event["event"]["event_id"]] = event["id"]
            self.from_script.append({"id": event["id"], "event_id": event["event"]["event_id"], "app": event["app"],
                                     "at": event["event"]["at"], "before_session": session})
        return made

    def ask_opens(self, script: EventScript, session: str, at: str, previous: Optional[Dict[str, str]],
                  following: Optional[Dict[str, str]], start: str, said: List[Dict[str, Any]],
                  of_session: Dict[str, str], not_before: Optional[str] = None) -> Optional[Dict[str, str]]:
        """Ask the task's script whether an optional session is held. What is
        due by its time has not been applied. A time it gives before
        `not_before`, where the session before ended (the agent let time pass
        in it), is that one."""
        answer = script.opens({**self._given(session, at, previous, start, said, of_session), "next": following})
        if answer and "at" in answer and not_before is not None and instant(answer["at"]) < instant(not_before):
            answer["at"] = not_before
        return answer

    def _given(self, session: str, at: str, previous: Optional[Dict[str, str]], start: str,
               said: List[Dict[str, Any]], of_session: Dict[str, str]) -> Dict[str, Any]:
        """What the task's script is given, whatever it is asked."""
        return {
            "session": {"id": session, "at": at}, "previous": previous, "start": start,
            "apps": {app: self.world.snapshot(app)["snapshot"] for app in self.world.apps},
            "chat": {"messages": said},
            # Each by the name the script knows it by: the `id` it returned it with, as the adapter has it.
            "delivered": [{**event, "id": self.known_as.get(event["id"], event["id"]),
                           "session": of_session.get(event["id"])} for event in self.delivered],
        }

    def _falling_due(self) -> List[Tuple[Any, DueRule, Dict[str, Any], Dict[str, Any]]]:
        """The records waiting in the Apps now that have no event yet, each
        as (its time, its rule, the record, its event), in order of time."""
        taken = self._made | set(self.applied) | {event.event_id for event in self._pending}
        found = []
        for rule in self.due:
            for when, record, event in waiting(rule, self.world.snapshot(rule.app)["snapshot"]):
                if event["event_id"] not in taken:
                    found.append((when, rule, record, event))
        return sorted(found, key=lambda item: (item[0], item[3]["event_id"]))

    def _queue_due(self, target: Any) -> None:
        """Put on the timeline the event of each record whose time comes by
        `target`. The Apps are read as they stand, so what the event before
        changed is seen."""
        for when, rule, record, event in self._falling_due() if self.due else ():
            if when > target:
                break
            self._made.add(event["event_id"])
            self.add(rule.to, event, reaction=False, skip_if_refused=rule.skip_if_refused)
            self.from_due.append({"event_id": event["event_id"], "app": rule.to, "at": event["at"],
                                  "for": {"app": rule.app, "each": rule.each, "id": record.get("id")}})

    def upcoming(self) -> List[Timed]:
        """The events waiting, and with them, not yet on the timeline, those
        of the records that are waiting in the Apps as they stand now: an
        agent may still change such a record before its time."""
        coming = [WorldEvent(app=rule.to, event=event, index=20_000 + number, skip_if_refused=rule.skip_if_refused)
                  for number, (_, rule, _, event) in enumerate(self._falling_due())] if self.due else []
        return sorted(self._pending + coming, key=lambda e: (instant(e.at), e.index))

    def next_at(self) -> Optional[str]:
        """The time of the next event that is waiting, if any."""
        coming = self.upcoming()
        return coming[0].at if coming else None

    def add(self, app: str, event: Dict[str, Any], only_if: Tuple[Condition, ...] = (),
            unless: Tuple[Condition, ...] = (), reaction: bool = True,
            skip_if_refused: Optional[Tuple[str, ...]] = None) -> WorldEvent:
        """Put an event a reaction set off on the timeline, at its own time,
        with the reaction's own conditions, looked at when that time comes.
        An event the task's script made is put there the same way, and is no
        reaction. At the same instant it comes after the timeline's own."""
        added = WorldEvent(app=app, event=event, index=len(self.applied) + len(self._pending) + 10_000,
                           only_if=only_if, unless=unless, reaction=reaction, skip_if_refused=skip_if_refused)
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
        while True:
            self._queue_due(target)
            if not self._pending or instant(self._pending[0].at) > target:
                break
            event = self._pending[0]
            why = "" if isinstance(event, Delivery) else self.reactor.holds_back(event.only_if, event.unless)
            if why:
                # Its time has come and its condition does not hold: it does not happen.
                self._pending.pop(0)
                self.left_out.append({"event_id": event.event_id, "at": event.at, "why": why})
                if event.reaction:
                    # A reaction held back has not happened: a call the agent
                    # made since that would set it off does so now.
                    again = self.reactor.held_back(event.event_id, why)
                    if again is not None:
                        self.add(again["app"], again["event"], again["only_if"], again["unless"])
                continue
            if not isinstance(event, Delivery) and (event.only_if or event.unless):
                self.held.append({"event_id": event.event_id, "at": event.at,
                                  "conditions": self.reactor.why_held(event.only_if, event.unless)})
            if isinstance(event, Delivery):
                self.world.advance_all(event.at, f"{label}:{event.event_id}")
                self.world.publish(event.publisher, event.event_id, event.message)
            else:
                # Asked only where the task lets the App refuse the event: otherwise a refusal stops the run there.
                result = self.world.apply_event(event.app, event.event, may_be_refused=event.skip_if_refused) \
                    if event.skip_if_refused is not None else self.world.apply_event(event.app, event.event)
                if event.skip_if_refused is not None and result.get("status") != "committed":
                    self._pending.pop(0)
                    self.skipped.append({"event_id": event.event_id, "app": event.app, "at": event.at,
                                         "status": result.get("status"), "why": result.get("message") or "",
                                         "during": label})
                    continue
            self._pending.pop(0)
            self.applied.append(event.event_id)
            self.delivered.append({"id": event.event_id, "at": event.at,
                                   "app": event.publisher if isinstance(event, Delivery) else event.app})
            done.append(event)
        self.world.advance_all(to, label)
        return done
