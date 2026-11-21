"""What happens because of what the agent did.

A timeline of events written in advance cannot answer the agent. Two things
here let it. Both are scripts of the task's author, with no model in them, so
a run that makes the same calls gets the same world.

- A **reaction** is something that happens some time after the agent makes a
  certain call: `to` says which call, `after` how long, and the rest is an
  event as in `events`. This is how another person answers: "if the agent
  asks Eli, Eli says yes twenty minutes later; if it does not ask, he never
  does" is a reaction whose event is Eli's message arriving. A reaction
  happens at most once in a run.
- An event of the timeline may carry `only_if` or `unless`: it happens at
  its time only if the agent has made a certain call by then, or only if it
  has not ("the credit posts only if the dispute was filed", "the hold
  expires unless it was confirmed").

A call counts when it reached an App and succeeded. What the agent said in
the conversation is not a call and sets nothing off.

What a call says is its arguments, together with those of the earlier calls
that made or changed the same record. Sending a mail is a call that names
only the draft; the words and the recipient are in the call that wrote the
draft, and `contains` finds them there.

Time does not move inside a turn, so what a reaction brings is in the Apps
from the next session at or after its time. A task with reactions also gives
the agent a tool to let time pass inside a session (`wait`, see session.py).

What is not here: another person played by a model, and a mailbox of their
own for what the agent sends them. The agent's message is still only a record
in the user's App; the reaction is what the author says comes back.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Dict, List, Optional, Sequence, Tuple

OK = ("ok", "committed")  # the statuses of a call that succeeded
AT = "{at}"  # in a reaction's payload: the time at which it happens
_DELAY = re.compile(r"^(\d+)\s*([smhd])$")
_UNIT = {"s": 1, "m": 60, "h": 3600, "d": 86400}


@dataclass(frozen=True)
class Condition:
    """A kind of call by the agent."""

    tools: Tuple[str, ...]
    contains: Tuple[str, ...]  # texts that must all be in what the call says, whatever the case
    sessions: Tuple[str, ...]  # only calls made in these sessions; empty for any

    def met_by(self, call: Dict[str, Any]) -> bool:
        return (call["tool"] in self.tools
                and (not self.sessions or call["session"] in self.sessions)
                and all(text.lower() in call["text"] for text in self.contains))

    def words(self) -> str:
        said = f" with {', '.join(repr(text) for text in self.contains)}" if self.contains else ""
        return f"a call of {' or '.join(self.tools)}{said}"


@dataclass(frozen=True)
class Reaction:
    id: str
    to: Condition
    after: int  # seconds
    app: str
    operation: str
    payload: Dict[str, Any]


def delay(text: Any) -> Optional[int]:
    """`90s`, `20m`, `2h` or `1d` as seconds; None when it is none of these."""
    found = _DELAY.match(text.strip()) if isinstance(text, str) else None
    return int(found.group(1)) * _UNIT[found.group(2)] if found else None


def _strings(value: Any) -> Optional[Tuple[str, ...]]:
    items = [value] if isinstance(value, str) else value
    if isinstance(items, list) and all(isinstance(item, str) and item.strip() for item in items):
        return tuple(item.strip() for item in items)
    return None


def read_condition(raw: Any, where: str, sessions: Sequence[str], problems: List[str]) -> Optional[Condition]:
    if not isinstance(raw, dict) or "tool" not in raw:
        problems.append(f"{where}: expected a mapping with 'tool', and optionally 'contains' and 'sessions'")
        return None
    unknown = sorted(set(raw) - {"tool", "contains", "sessions"})
    if unknown:
        problems.append(f"{where}: unknown keys {unknown}")
    tools, contains = _strings(raw["tool"]), _strings(raw.get("contains", []))
    named = _strings(raw.get("sessions", []))
    if not tools:
        problems.append(f"{where}: 'tool' is the name of a tool, or a list of names")
    if contains is None:
        problems.append(f"{where}: 'contains' is a text, or a list of texts")
    if named is None:
        problems.append(f"{where}: 'sessions' is a list of session ids")
    for name in named or ():
        if name not in sessions:
            problems.append(f"{where}: '{name}' is not a session of the task")
    if not tools or contains is None or named is None:
        return None
    return Condition(tools=tools, contains=contains, sessions=named)


def read_conditions(raw: Any, where: str, sessions: Sequence[str], problems: List[str]) -> Tuple[Condition, ...]:
    """One condition, or a list of which every one must hold."""
    items = raw if isinstance(raw, list) else [raw]
    found = [read_condition(item, f"{where}[{index}]" if isinstance(raw, list) else where, sessions, problems)
             for index, item in enumerate(items)]
    return tuple(condition for condition in found if condition is not None)


def read_reactions(raw: Any, apps: Sequence[str], sessions: Sequence[str], taken: Sequence[str], where: str,
                   problems: List[str]) -> List[Reaction]:
    """The `reactions` of a timeline. `taken` is the ids its events use."""
    if raw is None:
        return []
    if not isinstance(raw, list):
        problems.append(f"{where}: 'reactions' is a list")
        return []
    out: List[Reaction] = []
    keys = ("id", "to", "after", "app", "operation", "payload")
    for index, item in enumerate(raw):
        here = f"{where}: reactions[{index}]"
        if not isinstance(item, dict):
            problems.append(f"{here}: expected a mapping")
            continue
        missing = [key for key in keys if key not in item]
        unknown = sorted(set(item) - set(keys))
        if missing or unknown:
            problems.append(f"{here}: " + "; ".join(
                ([f"missing {missing}"] if missing else []) + ([f"unknown keys {unknown}"] if unknown else [])))
            if missing:
                continue
        ident, seconds = item["id"], delay(item["after"])
        condition = read_condition(item["to"], f"{here}: to", sessions, problems)
        if not isinstance(ident, str) or not ident.strip():
            problems.append(f"{here}: 'id' must be text")
        elif ident in taken or ident in {reaction.id for reaction in out}:
            problems.append(f"{here}: the id '{ident}' is used twice; a reaction's id is also its event's id")
        if seconds is None:
            problems.append(f"{here}: 'after' is a number and a unit, such as 20m, 2h or 1d; got {item['after']!r}")
        if item["app"] not in apps:
            problems.append(f"{here}: App '{item['app']}' is not one of the task's Apps")
        if not isinstance(item["operation"], str) or not item["operation"].strip():
            problems.append(f"{here}: 'operation' must be text")
        if not isinstance(item["payload"], dict):
            problems.append(f"{here}: 'payload' is a mapping")
        if condition is None or seconds is None or not isinstance(item["payload"], dict) or not isinstance(ident, str):
            continue
        out.append(Reaction(id=ident, to=condition, after=seconds, app=item["app"],
                            operation=str(item["operation"]), payload=item["payload"]))
    return out


def _at(value: Any, moment: str) -> Any:
    """The payload with the time of the reaction written in where `{at}` stands."""
    if isinstance(value, str):
        return value.replace(AT, moment)
    if isinstance(value, list):
        return [_at(item, moment) for item in value]
    if isinstance(value, dict):
        return {key: _at(item, moment) for key, item in value.items()}
    return value


class Reactor:
    """Keeps what the agent has done in the Apps and says what follows."""

    def __init__(self, reactions: Sequence[Reaction] = ()) -> None:
        self.reactions = list(reactions)
        self.calls: List[Dict[str, Any]] = []
        self.set_off: List[Dict[str, Any]] = []  # each reaction that was set off, and by what
        self._said: Dict[Tuple[str, str], str] = {}  # what the calls on one record of one App have said

    def note(self, session: str, at: Any, seq: int, tool: str, arguments: Dict[str, Any],
             result: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Record a call the agent made in an App at the instant `at`, and
        return the events it sets off: `[{"reaction", "app", "event"}]`, each
        an event envelope at its own time. A call that did not succeed is not
        recorded and sets nothing off."""
        if result.get("status") not in OK:
            return []
        own = json.dumps(arguments, ensure_ascii=False).lower()
        # The record the call is about: the one it names, or the one it made.
        records = {(tool.split(".", 1)[0], ident) for ident in (arguments.get("id"), result.get("id"))
                   if isinstance(ident, str) and ident}
        text = " ".join([own] + [self._said[record] for record in sorted(records) if record in self._said])
        for record in records:
            self._said[record] = " ".join(part for part in (self._said.get(record), own) if part)
        call = {"session": session, "seq": seq, "tool": tool, "text": text}
        self.calls.append(call)
        out = []
        done = {entry["reaction"] for entry in self.set_off}
        for reaction in self.reactions:
            if reaction.id in done or not reaction.to.met_by(call):
                continue
            due = (at + timedelta(seconds=reaction.after)).isoformat()
            self.set_off.append({"reaction": reaction.id, "session": session, "by_call": seq, "at": due})
            out.append({"reaction": reaction.id, "app": reaction.app, "event": {
                "event_id": reaction.id, "at": due, "operation": reaction.operation,
                "payload": _at(reaction.payload, due)}})
        return out

    def happened(self, condition: Condition) -> bool:
        return any(condition.met_by(call) for call in self.calls)

    def holds_back(self, only_if: Sequence[Condition], unless: Sequence[Condition]) -> str:
        """Why an event with these conditions does not happen now; empty when it does."""
        for condition in only_if:
            if not self.happened(condition):
                return f"the agent had made no {condition.words()[2:]}"
        for condition in unless:
            if self.happened(condition):
                return f"the agent had made {condition.words()}"
        return ""
