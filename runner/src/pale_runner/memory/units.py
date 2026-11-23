"""Earlier conversations cut into units, the pieces a selective memory keeps,
finds and shows.

A unit is one entry of a conversation as `conversation.jsonl` holds it (a
message of the person or of the agent, a note, an event, the hint), except
that a tool call and its result are one unit: a result without its call
means little, and a call without its result says nothing of what happened.
Bookkeeping entries (time passing, an ended turn, a fault) are not units.

A unit keeps its entries as they were, so that what a memory shows the agent
reads like the conversation it came from; `text` is its plain-text form, for
retrieval and for memories that write notes.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Dict, List, Sequence

# The entries an agent is shown of a conversation; the others are the record's.
SHOWN = ("user", "assistant", "note", "event", "hint", "no_reply", "tool_call", "tool_result", "memory")
SAID = ("user", "assistant", "note", "event", "hint")  # what a query is made of
RESULT_CHARS = 2000  # of a tool result, in a unit's text


@dataclass
class Unit:
    session: str
    at: str  # when the session began
    position: int  # the unit's place among its session's units
    items: List[Dict[str, Any]] = field(default_factory=list)
    text: str = ""

    @property
    def key(self) -> str:
        return f"{self.session}#{self.position}"


def _text(item: Dict[str, Any], owner: str) -> str:
    role = item.get("role")
    if role == "user":
        return f"{owner}: {item.get('text', '')}"
    if role == "assistant":
        return f"assistant: {item.get('text', '')}"
    if role == "note":
        return f"assistant's note: {item.get('text', '')}"
    if role == "tool_call":
        return f"assistant called {item.get('tool')} {json.dumps(item.get('arguments'), ensure_ascii=False)}"
    if role == "tool_result":
        result = json.dumps(item.get("result"), ensure_ascii=False)
        cut = result if len(result) <= RESULT_CHARS else result[:RESULT_CHARS] + " ..."
        return f"result: {cut}"
    if role == "no_reply":
        return f"({owner} did not reply)"
    return f"{role}: {item.get('text', '')}"


def units_of(session: Dict[str, Any], owner: str = "the person") -> List[Unit]:
    """The units of one conversation, `{"session", "at", "items"}`, in order."""
    out: List[Unit] = []
    for item in session.get("items", []):
        if item.get("role") not in SHOWN:
            continue
        if item.get("role") == "tool_result" and out and out[-1].items[-1].get("role") == "tool_call":
            out[-1].items.append(item)
            out[-1].text += "\n" + _text(item, owner)
            continue
        out.append(Unit(session=session["session"], at=session["at"], position=len(out), items=[item],
                        text=_text(item, owner)))
    return out


def shown(units: Sequence[Unit]) -> List[Dict[str, Any]]:
    """Units as a memory shows them: by conversation, oldest first, each in its
    place within the conversation."""
    sessions: Dict[str, Dict[str, Any]] = {}
    for unit in sorted(units, key=lambda u: (u.at, u.session, u.position)):
        entry = sessions.setdefault(unit.session, {"session": unit.session, "at": unit.at, "items": []})
        entry["items"].extend(unit.items)
    return list(sessions.values())


def query_of(now: Dict[str, Any], owner: str = "the person", last: int = 4) -> str:
    """What the conversation in progress is about, as a selective memory
    searches with it: its last few things said (by the person, the agent, an
    event, the hint). Empty when nothing has been said yet."""
    said = [item for item in now.get("items", []) if item.get("role") in SAID and item.get("text")]
    return "\n".join(_text(item, owner) for item in said[-last:])
