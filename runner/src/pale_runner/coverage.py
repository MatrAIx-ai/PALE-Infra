"""How much history a task has: the distinct calendar dates of the records it
loads before its first session, as the project's submission rules ask a task
to report them (upstream docs/submission-evidence.md, "Task history depth" and
"Reproducible count"; docs/lifepack.md here).

The records counted are the ones the task actually loads: each App's seed, as
the runner reads it, and the conversations from before the task. Each record
is dated by its occurrence or receipt (DATE_FIELDS, or the task's own choice in
task.toml), in one declared IANA time zone. What is counted, what is left out
and why, and every problem are in the report; nothing is dropped silently.

    [metadata.pale]
    timezone = "America/New_York"
    history = { "contacts.contacts" = "created_at", "mail.messages" = "received_at" }

A source is `<app>.<collection>`. A field is a top-level field of the record,
`versions[].at` for one date per version of a file, or "" to leave the
source out. Several fields separated by `|` are tried in order and the first
the record has dates it; several separated by `,` each date it, as a pull
request is opened, closed and merged: `"forge.pulls" = "created_at, merged_at"`.

A record is named in the report by its `id`. One that has none, or an id a
record of the source had before it, is named by its place in the source
(`#1` is the first), so that every record is counted, whatever an App calls
its identifier.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pale_user.layout import Layout
from pale_user.schema import FormatError, load_task

from pale_runner.timeline import SEED_FILE, load_world

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    import tomli as tomllib

# The date that says when a record happened or arrived, by App and collection.
# A collection not here is not counted unless the task names a field for it.
DATE_FIELDS = {
    "mail.messages": "sent_at|received_at",
    "messages.messages": "sent_at",
    "calendar.events": "start",
    "notes.notes": "created_at",
    "tasks.tasks": "created_at",
    "files.files": "versions[].at",
}
NOT_DATED = {"contacts.contacts": "a contact has no date of occurrence", "messages.conversations": "a conversation's "
             "messages are counted, not the conversation"}
PAST = "conversations before the task"
OLDER = date(2025, 1, 1)  # history before it is text-only history, reported apart


@dataclass
class Source:
    name: str
    file: str  # relative to the task's directory
    sha256: str
    field: str
    records: int = 0
    counted: Dict[str, List[str]] = field(default_factory=dict)  # record (_named): its dates
    excluded: List[Dict[str, str]] = field(default_factory=list)  # {"id", "reason"}

    def dates(self) -> List[str]:
        return sorted({day for days in self.counted.values() for day in days})


class CoverageError(Exception):
    pass


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _when(value: Any, zone: ZoneInfo) -> Tuple[Optional[date], Optional[datetime]]:
    """A date-only value as a date; a time as the instant in the zone. (None, None) when it is neither."""
    if not isinstance(value, str) or not value.strip():
        return None, None
    text = value.strip()
    try:
        if "T" not in text and len(text) == 10:
            return date.fromisoformat(text), None
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None, None
    moment = moment.replace(tzinfo=zone) if moment.tzinfo is None else moment.astimezone(zone)
    return moment.date(), moment


def _values(record: Dict[str, Any], spec: str) -> List[Any]:
    """The record's dates by its field spec: of `a|b` the first field that it has, of `a, b` every one it
    has, and of `versions[].at` one per version."""
    if "," in spec:
        return [value for part in spec.split(",") for value in _values(record, part.strip())]
    for name in (part.strip() for part in spec.split("|")):
        if name.endswith("[].at"):
            items = record.get(name[: -len("[].at")]) or []
            found = [item.get("at") for item in items if isinstance(item, dict) and item.get("at")]
            if found:
                return found
        elif record.get(name) not in (None, ""):
            return [record[name]]
    return []


def _named(rows: List[Dict[str, Any]]) -> List[str]:
    """What the report calls each record: its `id`, or its place in the source where that would not tell it apart."""
    out: List[str] = []
    for index, row in enumerate(rows, 1):
        ident = row.get("id")
        ident = "" if ident is None else str(ident)
        out.append(ident if ident and ident not in out else f"#{index}")
    return out


def _date_records(source: Source, rows: List[Dict[str, Any]], zone: ZoneInfo, cutoff: datetime,
                  problems: List[str]) -> None:
    """Count each record's dates that come before the cutoff; say why the others do not count."""
    for ident, row in zip(_named(rows), rows):
        source.records += 1
        if source.name == "files.files" and row.get("kind") == "folder":
            source.excluded.append({"id": ident, "reason": "a folder"})
            continue
        raw = _values(row, source.field)
        if not raw:
            source.excluded.append({"id": ident, "reason": f"no {source.field}"})
            problems.append(f"{source.name} {ident}: has no {source.field}")
            continue
        days = []
        for value in raw:
            day, moment = _when(value, zone)
            if day is None:
                source.excluded.append({"id": ident, "reason": f"not a date: {value!r}"})
                problems.append(f"{source.name} {ident}: {value!r} is not a date")
            elif moment is not None and moment >= cutoff or moment is None and day > cutoff.date():
                source.excluded.append({"id": ident, "reason": f"{value} is not before the first session"})
            elif moment is None and day == cutoff.date():
                source.excluded.append({"id": ident, "reason": f"{value} is the first session's date, with no time"})
                problems.append(f"{source.name} {ident}: dated {value}, the first session's date, with no time to "
                                "say whether it came before it")
            else:
                days.append(day.isoformat())
        if days:
            source.counted[ident] = sorted(set(days))


def _seed_file(layout: Layout, app: str) -> Path:
    if layout.lifepack:
        meta = json.loads(layout.path("meta").read_text(encoding="utf-8"))
        entry = next(entry for entry in meta["apps"] if entry["app_id"] == app)
        return layout.path("workspace") / entry.get("dir", app) / SEED_FILE
    return layout.path("apps") / f"{app}.json"


def _settings(root: Path, timezone: Optional[str]) -> Tuple[str, str, Dict[str, str]]:
    """The time zone (from the caller, else task.toml, else the starting state's
    own in meta.json) and the task's own date fields."""
    pale = {}
    toml = root / "task.toml"
    if toml.is_file():
        pale = (tomllib.loads(toml.read_text(encoding="utf-8")).get("metadata") or {}).get("pale") or {}
    zone, said = (timezone, "--timezone") if timezone else (pale.get("timezone"), "task.toml")
    layout = Layout.of(root)
    if not zone and layout.lifepack and layout.path("meta").is_file():
        try:
            zone, said = json.loads(layout.path("meta").read_text(encoding="utf-8")).get("timezone"), layout.name("meta")
        except (ValueError, AttributeError):
            zone = None
    if not zone or not isinstance(zone, str):
        raise CoverageError("no time zone: declare one, as task.toml's [metadata.pale] timezone = \"<IANA name>\", "
                            "as meta.json's \"timezone\", or with --timezone")
    chosen = pale.get("history") or {}
    if not isinstance(chosen, dict) or not all(isinstance(v, str) for v in chosen.values()):
        raise CoverageError("task.toml [metadata.pale] history: a table of \"<app>.<collection>\" = \"<field>\"")
    return zone, said, chosen


def coverage(task_dir: Any, timezone: Optional[str] = None) -> Dict[str, Any]:
    """The report of a task's history: its sources, what each counts and leaves out, and the dates."""
    root = Path(task_dir)
    zone_name, zone_from, chosen = _settings(root, timezone)
    try:
        zone = ZoneInfo(zone_name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise CoverageError(f"time zone {zone_name!r} is not an IANA name") from exc
    task = load_task(root)
    spec = load_world(root, task)
    layout = Layout.of(root)
    times = [info.at for info in task.sessions.values() if info.at]
    if not times:
        raise FormatError(["the task has no session with a time; the history is what comes before the first"])
    cutoff = min(datetime.fromisoformat(t.replace("Z", "+00:00")) for t in times).astimezone(zone)
    problems: List[str] = []
    sources: List[Source] = []
    for app, load in sorted(spec.apps.items()):
        path = _seed_file(layout, app)
        for collection, rows in sorted((load.get("data") or {}).items()):
            if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
                continue
            name = f"{app}.{collection}"
            spec_field = chosen.get(name, DATE_FIELDS.get(name))
            source = Source(name, str(path.relative_to(root)), _sha256(path), spec_field or "")
            if not spec_field:
                source.records = len(rows)
                why = "left out by task.toml" if name in chosen else NOT_DATED.get(
                    name, f"no date field known for it; name one in task.toml's history, \"{name}\" = \"<field>\"")
                source.excluded = [{"id": ident, "reason": why} for ident in _named(rows)]
            else:
                _date_records(source, rows, zone, cutoff, problems)
            sources.append(source)
    if task.past:
        path = layout.path("past")
        source = Source(PAST, str(path.relative_to(root)), _sha256(path), "at")
        _date_records(source, [{"id": past.id, "at": past.at} for past in task.past], zone, cutoff, problems)
        sources.append(source)

    every: Dict[str, List[str]] = {}
    for source in sources:
        for ident, days in source.counted.items():
            for day in days:
                every.setdefault(day, []).append(f"{source.name}:{ident}")
    days = sorted(every)
    return {
        "schema": "pale.coverage/0.1",
        "task": str(root),
        "timezone": zone_name, "timezone_from": zone_from,
        "cutoff": cutoff.isoformat(), "cutoff_is": "the first session; history is what comes before it",
        "sources": [{"source": s.name, "file": s.file, "sha256": s.sha256, "field": s.field, "records": s.records,
                     "counted": len(s.counted), "dates": len(s.dates()),
                     "first": (s.dates() or [None])[0], "last": (s.dates() or [None])[-1],
                     "counted_records": s.counted, "excluded": s.excluded} for s in sources],
        "distinct_dates": len(days), "first": days[0] if days else None, "last": days[-1] if days else None,
        "before_2025": len([day for day in days if day < OLDER.isoformat()]),
        "dates": {day: every[day] for day in days},
        "problems": problems,
    }


def render(report: Dict[str, Any]) -> str:
    out = [f"History of {report['task']}, before the first session ({report['cutoff']}), "
           f"in {report['timezone']} (from {report['timezone_from']}):"]
    width = max([len(s["source"]) for s in report["sources"]] + [6])
    out.append(f"  {'source':<{width}}  {'field':<20} {'records':>7} {'counted':>7} {'dates':>5}  first       last")
    for s in report["sources"]:
        shown = s["field"] or "(not counted)"
        out.append(f"  {s['source']:<{width}}  {shown:<20} {s['records']:>7} {s['counted']:>7} {s['dates']:>5}  "
                   f"{s['first'] or '-':<10}  {s['last'] or '-'}")
        reasons: Dict[str, int] = {}
        for item in s["excluded"]:
            reasons[item["reason"]] = reasons.get(item["reason"], 0) + 1
        for reason, count in sorted(reasons.items()):
            out.append(f"  {'':<{width}}    left out, {count}: {reason}")
    count = report["distinct_dates"]
    out.append(f"All sources: {count} distinct date{'' if count == 1 else 's'}"
               + (f", from {report['first']} to {report['last']}" if report["first"] else "")
               + (f"; {report['before_2025']} of them before 2025-01-01 (older text-only history, reported apart)"
                  if report["before_2025"] else "") + ".")
    if report["problems"]:
        out.append(f"{len(report['problems'])} problem(s):")
        out += [f"  - {problem}" for problem in report["problems"]]
    return "\n".join(out)
