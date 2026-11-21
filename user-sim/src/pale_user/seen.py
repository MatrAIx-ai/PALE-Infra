"""What the person has seen in their own Apps, apart from the conversation.

Two things reach a person without the assistant telling them. What arrives
for them from outside (a mail, a message, a change someone else made) they see
when they next pick up their phone. And they look at their own Apps when they
have a reason to: by habit as a conversation starts, or when the assistant
says it did something they care about.

Both are taken here by code from the view the platform gives
(`interfaces.EnvironmentView`), as the task's author wrote them (`arrivals` in
goals.json, `looks` in history.yaml). No model searches an App, so the same
run shows the person the same things every time.

Whatever is taken from an App is something the assistant can read there too.
Seeing it gives the person no secret; it lets them stay consistent with their
own Apps, and lets an objection the author wrote depend on what is really
there and not only on what the assistant says.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Sequence

from pale_user.schema import Look

KIND_ARRIVAL = "arrival"
KIND_LOOK = "look"
VALUE_CHARS = 400  # of one field
ENTRY_CHARS = 1500  # of one thing seen


def _value(value: Any) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    text = " ".join(text.split())
    return text if len(text) <= VALUE_CHARS else text[:VALUE_CHARS].rstrip() + " [...]"


def _own_id(key: str) -> bool:
    """The record's own id, or the account it lies in: nothing a person reads.
    Other ids are kept, since who wrote a message is one of them."""
    return key in ("id", "uid") or key.endswith("account_id")


def _says_something(key: str, value: Any, arrived: bool = False) -> bool:
    """Whether a field tells a person anything. Left out: the record's own
    ids, what is empty, a switch that is off, and a reference made only of
    ids. Of something that arrived, also its times (the person is told when it
    arrived) and the App's own bookkeeping, which is kept as lists of records."""
    if _own_id(key) or value is None or value is False or value in ("", [], {}):
        return False
    if isinstance(value, dict) and all(inner == "id" or inner.endswith("_id") for inner in value):
        return False
    if arrived and (key.endswith("_at") or (isinstance(value, list) and all(isinstance(item, dict) for item in value))):
        return False
    return True


def describe(record: Any, fields: Sequence[str] = (), arrived: bool = False) -> str:
    """One record as a person takes it in: `field: value; field: value`.

    With `fields`, those in that order. Without, every field that says
    something (see `_says_something`).
    """
    if not isinstance(record, dict):
        return _value(record)
    if fields:
        keys = [key for key in fields if key in record]
    else:
        keys = [key for key, value in record.items() if _says_something(key, value, arrived)]
    text = "; ".join(f"{key}: {_value(record[key])}" for key in keys)
    return text if len(text) <= ENTRY_CHARS else text[:ENTRY_CHARS].rstrip() + " [...]"


def arrival(event: Dict[str, Any]) -> Dict[str, Any]:
    """Something that reached one of the person's Apps from outside."""
    return {"kind": KIND_ARRIVAL, "rule": None, "app": event.get("app"), "at": event.get("at"),
            "text": f"{event.get('operation') or 'event'}: {describe(event.get('payload'), arrived=True)}"}


def looked(look: Look, data: Optional[Dict[str, Any]], at: Optional[str]) -> Optional[Dict[str, Any]]:
    """What the person saw when they looked, or None when there is no App to
    look at. A look that finds nothing says so: that is also something seen."""
    if data is None:
        return None
    found = data.get(look.collection)
    records = list(found.values()) if isinstance(found, dict) else found if isinstance(found, list) else None
    if records is None:
        text = f"there is no '{look.collection}' there"
    else:
        wanted = look.match.lower()
        hits = [r for r in records if not wanted or wanted in json.dumps(r, ensure_ascii=False).lower()]
        shown = hits[: look.limit]
        text = " | ".join(describe(record, look.fields) for record in shown) or "nothing"
        if len(hits) > len(shown):
            text += f" | and {len(hits) - len(shown)} more"
    about = f" for \"{look.match}\"" if look.match else ""
    return {"kind": KIND_LOOK, "rule": look.id, "app": look.app, "at": at,
            "text": f"{look.collection}{about}: {text}"}


def lines(entries: Sequence[Dict[str, Any]], when: Any = None) -> List[str]:
    """Things seen, as lines of a prompt. `when` turns a time into words."""
    out = []
    for entry in entries:
        at = (when(entry.get("at")) if when else entry.get("at")) or ""
        if entry["kind"] == KIND_ARRIVAL:
            head = f"arrived in {entry.get('app') or 'an app'}" + (f", {at}" if at else "")
        else:
            head = f"you looked at {entry.get('app')}" + (f", {at}" if at else "")
        out.append(f"- [{head}] {entry['text']}")
    return out


def text_of(seen: Optional[Dict[str, List[Dict[str, Any]]]]) -> str:
    """Everything seen so far as one text, for telling a detail the person
    read in their own App from one they should not know."""
    return " ".join(entry["text"] for entries in (seen or {}).values() for entry in entries)
