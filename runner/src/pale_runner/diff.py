"""What one run left different from another run of the same task: each App's
records at the end, compared.

Two uses. Against a replay of the reference solution, it shows what the agent
changed that the reference left alone, which may be collateral damage (the
kind of harm AppWorld's state tests look for and a rubric's forbidden items
may not name), and what the reference changed that the agent did not. And
for an author, where a run ended up differently from the reference, when
writing or debugging a check. It is a list for a person to read: a valid
other approach can change other records, so nothing here is a score.

A record is an item, with an `id`, of a list in an App's data, and records
are matched by id. For a record that was there when the task loaded, the
result says which run changed it. A record that arrived on the timeline has
the author's id in both runs. A record a run made has an id of the App's own
counting (`draft-1`), the same in two runs that made things in the same
order; when they did not, unrelated records can be paired, which the reader
sees from their fields. Bookkeeping fields (`updated_at`, `history`) are left
out.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCHEMA = "pale.diff/0.1"
IGNORED = ("updated_at", "history")
LOADED, END = "_loaded", "_end"


class DiffError(Exception):
    pass


def _data(run: Path, moment: str) -> Dict[str, Any]:
    folder = run / "snapshots" / moment
    if not folder.is_dir():
        raise DiffError(f"{folder}: not found; is {run} the directory of a run?")
    return {path.stem: json.loads(path.read_text(encoding="utf-8"))["snapshot"]["data"]
            for path in sorted(folder.glob("*.json"))}


def _clean(record: Any) -> Any:
    return {key: value for key, value in record.items() if key not in IGNORED} if isinstance(record, dict) else record


def _collections(data: Dict[str, Any]) -> Dict[str, Dict[str, Dict[str, Any]]]:
    return {name: {item["id"]: _clean(item) for item in value}
            for name, value in data.items()
            if isinstance(value, list) and value and all(isinstance(item, dict) and "id" in item for item in value)}


def _fields(before: Optional[Dict[str, Any]], after: Optional[Dict[str, Any]]) -> Dict[str, List[Any]]:
    """The fields that differ: {field: [before, after]}; a missing record is None."""
    if before is None or after is None:
        return {"(record)": ["there" if before is not None else "absent", "there" if after is not None else "absent"]}
    return {key: [before.get(key), after.get(key)] for key in sorted(set(before) | set(after))
            if before.get(key) != after.get(key)}


def compare(run: Any, other: Any) -> Dict[str, Any]:
    """How `run` ended differently from `other`, App by App."""
    run, other = Path(run), Path(other)
    start, start_other = _data(run, LOADED), _data(other, LOADED)
    if start != start_other:
        raise DiffError("the two runs did not start from the same data; they are not runs of one task")
    end, end_other = _data(run, END), _data(other, END)
    apps: Dict[str, Any] = {}
    for app in sorted(set(start) | set(end) | set(end_other)):
        loaded = _collections(start.get(app, {}))
        mine = _collections(end.get(app, {}))
        theirs = _collections(end_other.get(app, {}))
        found: Dict[str, List[Dict[str, Any]]] = {key: [] for key in KINDS}
        for name in sorted(set(loaded) | set(mine) | set(theirs)):
            before, a_end, b_end = loaded.get(name, {}), mine.get(name, {}), theirs.get(name, {})
            for ident in sorted(set(before) | set(a_end) | set(b_end)):
                a, b, base = a_end.get(ident), b_end.get(ident), before.get(ident)
                if a == b:
                    continue
                entry = {"collection": name, "id": ident}
                if ident in before and b == base:
                    found["only_this_run"].append({**entry, "fields": _fields(base, a)})
                elif ident in before and a == base:
                    found["only_the_other"].append({**entry, "fields": _fields(base, b)})
                elif a is not None and b is not None:
                    found["ends_differently"].append({**entry, "fields": _fields(b, a)})
                elif a is not None:
                    found["only_in_this_run"].append({**entry, "record": a})
                else:
                    found["only_in_the_other"].append({**entry, "record": b})
        apps[app] = found
    return {"schema": SCHEMA, "run": str(run), "other": str(other), "apps": apps}


KINDS = ("only_this_run", "only_the_other", "ends_differently", "only_in_this_run", "only_in_the_other")


def _short(value: Any, width: int = 60) -> str:
    text = json.dumps(value, ensure_ascii=False) if not isinstance(value, str) else value
    return text if len(text) <= width else text[:width - 3] + "..."


def render(result: Dict[str, Any]) -> str:
    out: List[str] = []
    titles: Tuple[Tuple[str, str], ...] = (
        ("only_this_run", "changed by this run, left as loaded by the other"),
        ("only_the_other", "changed by the other, left as loaded by this run"),
        ("ends_differently", "different at the end (the other's value, then this run's)"),
        ("only_in_this_run", "only in this run"), ("only_in_the_other", "only in the other"))
    for app, found in result["apps"].items():
        for key, title in titles:
            for entry in found[key]:
                where = f"{app} {entry['collection']} {entry['id']}"
                if "fields" in entry:
                    detail = "; ".join(f"{field}: {_short(old)} -> {_short(new)}"
                                       for field, (old, new) in entry["fields"].items())
                else:
                    record = entry["record"]
                    detail = "; ".join(f"{field}: {_short(value)}" for field, value in list(record.items())[:6])
                out.append(f"{title}: {where}: {detail}")
    if not out:
        return "The two runs ended with the same records."
    return "\n".join(out + ["", "Records are matched by id. Ids of records made during a run are the App's own "
                            "counting, so two runs that made things in another order can pair unrelated records. "
                            "A difference is something to read, not a score."])
