"""What happens because of what the agent did.

A timeline of events written in advance cannot answer the agent. Two things
here let it. Both are scripts of the task's author, with no model in them, so
a run that makes the same calls gets the same world.

- A **reaction** is something that happens some time after the agent makes a
  certain call: `to` says which call, `after` how long, and the rest is an
  event as in `events`. This is how another person answers: "if the agent
  asks Eli, Eli says yes twenty minutes later; if it does not ask, he never
  does" is a reaction whose event is Eli's message arriving. A reaction
  happens at most once in a run. What it brings may take values from the
  call that set it off: `{call.to}` is a field of the record the call is
  about, as `with` reads it, and `{result.id}` a value the App answered the
  call with, so an answer names the very request the agent made. It may
  carry `only_if` or `unless` of its own, looked at when its time comes
  ("the approval comes unless the agent withdrew that request"), whose
  `with` may take the same values. One that is held back has not happened:
  the next call that would set it off does.
- An event of the timeline may carry `only_if` or `unless`: it happens at
  its time only if the agent has made a certain call by then, or only if it
  has not ("the credit posts only if the dispute was filed", "the hold
  expires unless it was confirmed").

A condition may also say that the call `follows` a reaction: it counts only
if it was made after what that reaction brought had arrived. This is how a
person answers more than once, each time to what the agent did after their
last answer: Owen's counter-offer is a reaction to the agent's offer, and
Owen's acceptance a reaction to an agent's call that follows the
counter-offer. The exchange stays a script: what the person says at each step
is the author's, and which step comes depends only on the agent's calls.

An **interjection** is the user's: a line the user writes while the agent is
still at work, set off by a call of the agent ("Stop, pause everything." once
the first message has been archived). It is given to the agent with the
result of the call that set it off, at once, or, with `when: next_message`,
in answer to the next thing the agent tells the user after that call ("Stop"
on reading the first report that something was archived); when the turn ends
and the agent has told them nothing, the user writes then. It is part of the
user's own conversation from then on. Like a reaction it is the author's
words and happens at most once.

A call counts when it reached an App and succeeded. What the agent said in
the conversation is not a call and sets nothing off.

What a call says is its arguments, together with those of the earlier calls
that made or changed the same record. Sending a mail is a call that names
only the draft; the words and the recipient are in the call that wrote the
draft, and `contains` finds them there. `with` asks for a field of the
record to have a value ("to" is Alex, the conversation is Eli's): it is
exact where `contains` finds any text anywhere, so that "accept" is not
found in "can't accept".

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
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Sequence, Tuple

OK = ("ok", "committed")  # the statuses of a call that succeeded
# In a reaction's payload: `{at}`, the time at which it happens. There and in
# the `with` of its own `only_if` and `unless`: `{call.<field>}`, a field of
# the record the call that set it off is about, and `{result.<field>}`, a
# value the App answered that call with.
_SLOT = re.compile(r"\{(?:(at)|(call|result)\.([A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*))\}")
_DELAY = re.compile(r"^(\d+)\s*([smhd])$")
_UNIT = {"s": 1, "m": 60, "h": 3600, "d": 86400}


@dataclass(frozen=True)
class Condition:
    """A kind of call by the agent."""

    tools: Tuple[str, ...]
    contains: Tuple[str, ...]  # texts that must all be in what the call says, whatever the case
    sessions: Tuple[str, ...]  # only calls made in these sessions; empty for any
    follows: Optional[str] = None  # only calls made once what this reaction brought had arrived
    fields: Tuple[Tuple[str, Any], ...] = ()  # `with`: fields of the record and the value each must have

    def met_by(self, call: Dict[str, Any], arrived: Optional[Dict[str, Any]] = None) -> bool:
        """`arrived`: each reaction set off so far, and the instant its event is due."""
        if self.follows is not None:
            due = (arrived or {}).get(self.follows)
            if due is None or call.get("at") is None or call["at"] < due:
                return False
        return (call["tool"] in self.tools
                and (not self.sessions or call["session"] in self.sessions)
                and all(text.lower() in call["text"] for text in self.contains)
                and all(_has(call.get("fields") or {}, name, value) for name, value in self.fields))

    def bound(self, source: Dict[str, Any]) -> "Condition":
        """This condition with what its `with` takes from a call written in."""
        if not takes([value for _, value in self.fields]):
            return self
        return replace(self, fields=tuple((name, _plain(fill(list(value) if isinstance(value, tuple) else value,
                                                               None, source), name))
                                          for name, value in self.fields))

    def words(self) -> str:
        said = f" with {', '.join(repr(text) for text in self.contains)}" if self.contains else ""
        where = (" where " + " and ".join(f"{name} is {value!r}" for name, value in self.fields)
                 if self.fields else "")
        after = f" after '{self.follows}' had arrived" if self.follows else ""
        return f"a call of {' or '.join(self.tools)}{said}{where}{after}"


# Arguments that say how a call is made, not what it is about.
NOT_FIELDS = ("expected_version", "request_id")


def fields_of(arguments: Dict[str, Any]) -> Dict[str, Any]:
    """A call's arguments as fields of the record it is about. What an update
    puts in `patch` is the record's own: `{"id": "d1", "patch": {"to": [...]}}`
    gives the record `to`."""
    out = {key: value for key, value in arguments.items() if key not in NOT_FIELDS and key != "patch"}
    patch = arguments.get("patch")
    if isinstance(patch, dict):
        out.update(patch)
    elif "patch" in arguments:
        out["patch"] = patch
    return out


class Lacking(Exception):
    """The call has no value of this name (`call.to`, `result.id`)."""


def takes(value: Any) -> List[str]:
    """What a payload, or the values of a `with`, take from the call:
    `["call.to", "result.id"]`, in the order written."""
    if isinstance(value, str):
        return [f"{kind}.{name}" for _, kind, name in _SLOT.findall(value) if kind]
    if isinstance(value, dict):
        value = list(value.values())
    if isinstance(value, (list, tuple)):
        return [found for item in value for found in takes(item)]
    return []


def _taken(source: Dict[str, Any], kind: str, name: str) -> Any:
    value: Any = source.get(kind)
    for part in name.split("."):
        if not isinstance(value, dict) or value.get(part) is None:
            raise Lacking(f"{kind}.{name}")
        value = value[part]
    return value


def fill(value: Any, moment: Optional[str], source: Dict[str, Any]) -> Any:
    """`value` with the time written in where `{at}` stands (when `moment` is
    given) and what the call gave where `{call.x}` or `{result.x}` stands.
    `source` is `{"call": the record's fields, "result": the App's answer}`.
    A text that is one such name and nothing else becomes the value itself,
    so a list stays a list and a number a number; inside a longer text it is
    written out. Raises `Lacking` when the call has no such value. One pass:
    what the agent wrote is never read for names in its turn."""
    if isinstance(value, list):
        return [fill(item, moment, source) for item in value]
    if isinstance(value, dict):
        return {key: fill(item, moment, source) for key, item in value.items()}
    if not isinstance(value, str):
        return value

    def one(found: "re.Match[str]") -> Any:
        if found.group(1):
            return moment if moment is not None else found.group(0)
        return _taken(source, found.group(2), found.group(3))

    whole = _SLOT.fullmatch(value)
    if whole:
        return json.loads(json.dumps(one(whole)))  # a copy: the record's own is not handed on
    return _SLOT.sub(lambda found: _written(one(found)), value)


def _written(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def _plain(value: Any, name: str) -> Any:
    """A value a field can be compared with: a text, a number, true or
    false, or a list of these (which asks for each of them)."""
    if isinstance(value, list) and value and all(_scalar(item) for item in value):
        return tuple(value)
    if not _scalar(value):
        raise Lacking(f"plain value for '{name}'")
    return value


def _instant(text: str) -> Optional[datetime]:
    """A date and time with its offset, as an instant; None for any other text."""
    if len(text) < 16 or text[10:11] not in ("T", "t", " "):
        return None
    try:
        found = datetime.fromisoformat(text[:-1] + "+00:00" if text[-1:] in ("Z", "z") else text)
    except ValueError:
        return None
    return found if found.tzinfo is not None else None


def _same(expected: Any, actual: Any) -> bool:
    """Whether a value of a record is the one a condition names. A list holds
    the value when one of its items is it. Texts are the same whatever the
    case and the spaces around them; two dates and times when they are the
    same instant. A number is never the same as a text or a yes/no."""
    if isinstance(actual, list):
        return any(_same(expected, item) for item in actual)
    if isinstance(expected, bool) or isinstance(actual, bool):
        return isinstance(expected, bool) and isinstance(actual, bool) and expected == actual
    if isinstance(expected, (int, float)):
        return isinstance(actual, (int, float)) and expected == actual
    if isinstance(expected, str) and isinstance(actual, str):
        first, second = _instant(expected.strip()), _instant(actual.strip())
        if first is not None and second is not None:
            return first == second
        return expected.strip().casefold() == actual.strip().casefold()
    return False


def _has(fields: Dict[str, Any], name: str, expected: Any) -> bool:
    """`name` may reach inside a mapping with dots (`address.city`). A list
    of values in a condition asks for every one of them."""
    value: Any = fields
    for part in name.split("."):
        if not isinstance(value, dict) or part not in value:
            return False
        value = value[part]
    wanted = expected if isinstance(expected, tuple) else (expected,)
    return all(_same(one, value) for one in wanted)


def _scalar(value: Any) -> bool:
    return (isinstance(value, (bool, int, float)) and not (isinstance(value, float) and value != value)) \
        or (isinstance(value, str) and bool(value.strip()))


def _read_fields(raw: Any, where: str, problems: List[str]) -> Optional[Tuple[Tuple[str, Any], ...]]:
    if not isinstance(raw, dict) or not raw:
        problems.append(f"{where}: 'with' is a mapping of a record's fields to the values they must have")
        return None
    out = []
    for name, value in raw.items():
        if not isinstance(name, str) or not name.strip() or any(not part for part in name.split(".")):
            problems.append(f"{where}: 'with' has the field {name!r}; a field is a name, or names joined by dots")
            return None
        if isinstance(value, list) and value and all(_scalar(item) for item in value):
            value = tuple(value)
        elif not _scalar(value):
            problems.append(f"{where}: 'with': '{name}' is a text, a number, true or false, or a list of these")
            return None
        out.append((name.strip(), value))
    return tuple(out)


@dataclass(frozen=True)
class Reaction:
    id: str
    to: Condition
    after: int  # seconds
    app: str
    operation: str
    payload: Dict[str, Any]
    # Looked at when its time comes, as an event's are; their `with` may take
    # values from the call that set the reaction off.
    only_if: Tuple[Condition, ...] = ()
    unless: Tuple[Condition, ...] = ()


# When the user writes an interjection: with the result of the call that set it off, or in answer to
# the agent's next message, at the latest as its turn ends.
AT_CALL, NEXT_MESSAGE = "call", "next_message"


@dataclass(frozen=True)
class Interjection:
    id: str
    to: Condition
    count: int  # on the call that is the count-th to meet `to`
    say: str
    when: str = AT_CALL


def delay(text: Any) -> Optional[int]:
    """`90s`, `20m`, `2h` or `1d` as seconds; None when it is none of these."""
    found = _DELAY.match(text.strip()) if isinstance(text, str) else None
    return int(found.group(1)) * _UNIT[found.group(2)] if found else None


def _strings(value: Any) -> Optional[Tuple[str, ...]]:
    items = [value] if isinstance(value, str) else value
    if isinstance(items, list) and all(isinstance(item, str) and item.strip() for item in items):
        return tuple(item.strip() for item in items)
    return None


def read_condition(raw: Any, where: str, sessions: Sequence[str], problems: List[str],
                   taking: bool = False) -> Optional[Condition]:
    """`taking`: its `with` may take values from a call (`{call.x}`), which
    only the `only_if` and `unless` of a reaction can: they have such a call."""
    if not isinstance(raw, dict) or "tool" not in raw:
        problems.append(f"{where}: expected a mapping with 'tool', and optionally 'with', 'contains', 'sessions' "
                        "and 'follows'")
        return None
    unknown = sorted(set(raw) - {"tool", "with", "contains", "sessions", "follows"})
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
    follows = raw.get("follows")
    if follows is not None and (not isinstance(follows, str) or not follows.strip()):
        problems.append(f"{where}: 'follows' is the id of a reaction")
        follows = None
    fields = _read_fields(raw["with"], where, problems) if "with" in raw else ()
    if fields and not taking:
        for found in takes([value for _, value in fields]):
            problems.append(f"{where}: 'with' takes '{{{found}}}' from a call, which only the 'only_if' and "
                            "'unless' of a reaction can: nothing else has a call to take it from")
    if not tools or contains is None or named is None or fields is None:
        return None
    return Condition(tools=tools, contains=contains, sessions=named, follows=follows.strip() if follows else None,
                     fields=fields)


def read_interjections(raw: Any, sessions: Sequence[str], taken: Sequence[str], where: str,
                       problems: List[str]) -> List[Interjection]:
    """The `interjections` of a timeline. `taken` is the ids its events and reactions use."""
    if raw is None:
        return []
    if not isinstance(raw, list):
        problems.append(f"{where}: 'interjections' is a list")
        return []
    out: List[Interjection] = []
    for index, item in enumerate(raw):
        here = f"{where}: interjections[{index}]"
        if not isinstance(item, dict) or not {"id", "to", "say"} <= set(item):
            problems.append(f"{here}: expected a mapping with 'id', 'to' and 'say', and optionally 'count' and 'when'")
            continue
        unknown = sorted(set(item) - {"id", "to", "say", "count", "when"})
        if unknown:
            problems.append(f"{here}: unknown keys {unknown}")
        ident, say, count, when = item["id"], item["say"], item.get("count", 1), item.get("when", AT_CALL)
        condition = read_condition(item["to"], f"{here}: to", sessions, problems)
        if not isinstance(ident, str) or not ident.strip():
            problems.append(f"{here}: 'id' must be text")
        elif ident in taken or ident in {found.id for found in out}:
            problems.append(f"{here}: the id '{ident}' is used twice")
        if not isinstance(say, str) or not say.strip():
            problems.append(f"{here}: 'say' is what the user writes, and cannot be empty")
        if not isinstance(count, int) or isinstance(count, bool) or count < 1:
            problems.append(f"{here}: 'count' is a whole number, 1 or more")
        if when not in (AT_CALL, NEXT_MESSAGE):
            problems.append(f"{here}: 'when' is '{AT_CALL}' (with the call's result, the default) or "
                            f"'{NEXT_MESSAGE}' (in answer to what the agent next tells the user)")
            continue
        if condition is None or not isinstance(ident, str) or not isinstance(say, str) or not say.strip() \
                or not isinstance(count, int) or isinstance(count, bool) or count < 1:
            continue
        out.append(Interjection(id=ident, to=condition, count=count, say=say.strip(), when=when))
    return out


def check_follows(conditions: Sequence[Tuple[str, Condition]], reactions: Sequence[Reaction],
                  problems: List[str]) -> None:
    """Every `follows` names a reaction of the task, and no reaction waits,
    through the ones it follows, on itself: such a reaction could never happen."""
    known = {reaction.id for reaction in reactions}
    for where, condition in conditions:
        if condition.follows is not None and condition.follows not in known:
            problems.append(f"{where}: 'follows' names '{condition.follows}', which is not a reaction of the task")
    parent = {reaction.id: reaction.to.follows for reaction in reactions}
    for reaction in reactions:
        seen, step = {reaction.id}, parent.get(reaction.id)
        while step is not None and step in parent:
            if step in seen:
                problems.append(f"reaction '{reaction.id}' follows, through {step!r}, a reaction that follows it: "
                                "it could never happen")
                break
            seen.add(step)
            step = parent.get(step)


def tool_problems(conditions: Sequence[Tuple[str, Condition]], tools: Sequence[Dict[str, Any]]) -> List[str]:
    """Conditions that no call of the agent could meet, given its tools as
    Core lists them: a tool it does not have, or, in `with`, a field that no
    tool of that App has (a field of `patch` counts as the record's own)."""
    by_name = {tool["name"]: tool for tool in tools}
    out: List[str] = []
    for where, condition in conditions:
        missing = [name for name in condition.tools if name not in by_name]
        if missing:
            out.append(f"{where}: the agent has no tool {', '.join(missing)}, so no call of it can count")
        apps, known = _fields_known(condition, tools)
        for name, _ in condition.fields:
            if name.split(".", 1)[0] not in known:
                out.append(f"{where}: 'with' names '{name}', and no tool of {', '.join(apps)} has such a field")
    return out


def _fields_known(condition: Condition, tools: Sequence[Dict[str, Any]]) -> Tuple[List[str], set]:
    """The Apps whose tools a condition names, and every field a record of
    theirs can be given by a call (a field of `patch` is the record's own)."""
    apps = {name.split(".", 1)[0] for name in condition.tools}
    known: set = set()
    for tool in tools:
        if tool["name"].split(".", 1)[0] in apps:
            properties = (tool.get("inputSchema") or {}).get("properties") or {}
            known |= set(properties) - set(NOT_FIELDS) - {"patch"}
            known |= set(((properties.get("patch") or {}).get("properties") or {}))
    return sorted(apps), known


def takes_problems(reactions: Sequence[Reaction], tools: Sequence[Dict[str, Any]]) -> List[str]:
    """Reactions that take from the call a field no call could give: `{call.x}`
    where no tool of the App has an `x`. What the App answers with
    (`{result.x}`) is not known before a run and is not checked here."""
    out: List[str] = []
    for reaction in reactions:
        apps, known = _fields_known(reaction.to, tools)
        named = takes(reaction.payload) + takes([value for condition in reaction.only_if + reaction.unless
                                                 for _, value in condition.fields])
        for found in dict.fromkeys(named):
            kind, name = found.split(".", 1)
            if kind == "call" and name.split(".", 1)[0] not in known:
                out.append(f"reaction '{reaction.id}': takes '{{{found}}}', and no tool of {', '.join(apps)} has "
                           f"a field '{name.split('.', 1)[0]}'")
    return out


def read_conditions(raw: Any, where: str, sessions: Sequence[str], problems: List[str],
                    taking: bool = False) -> Tuple[Condition, ...]:
    """One condition, or a list of which every one must hold."""
    items = raw if isinstance(raw, list) else [raw]
    found = [read_condition(item, f"{where}[{index}]" if isinstance(raw, list) else where, sessions, problems, taking)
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
        unknown = sorted(set(item) - set(keys) - {"only_if", "unless"})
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
        own = {key: read_conditions(item[key], f"{here}: {key}", sessions, problems, taking=True) if key in item else ()
               for key in ("only_if", "unless")}
        if condition is None or seconds is None or not isinstance(item["payload"], dict) or not isinstance(ident, str):
            continue
        out.append(Reaction(id=ident, to=condition, after=seconds, app=item["app"],
                            operation=str(item["operation"]), payload=item["payload"], **own))
    return out


class Reactor:
    """Keeps what the agent has done in the Apps and says what follows."""

    def __init__(self, reactions: Sequence[Reaction] = (), interjections: Sequence[Interjection] = ()) -> None:
        self.reactions = list(reactions)
        self.interjections = list(interjections)
        # Each interjection set off, the call that set it off, and (`made`, from
        # the session) whether it was made: a user who has left writes nothing.
        self.interjected: List[Dict[str, Any]] = []
        self.calls: List[Dict[str, Any]] = []
        # Each time a reaction was set off, and by what; with `held_back`, why
        # its own condition kept it from happening when its time came.
        self.set_off: List[Dict[str, Any]] = []
        self._by: List[Dict[str, Any]] = []  # the call behind each entry of `set_off`, in step with it
        # Calls that met a reaction's `to` and lacked a value it takes.
        self.not_set_off: List[Dict[str, Any]] = []
        self._said: Dict[Tuple[str, str], str] = {}  # what the calls on one record of one App have said
        self._fields: Dict[Tuple[str, str], Dict[str, Any]] = {}  # the fields they have given it

    def note(self, session: str, at: Any, seq: int, tool: str, arguments: Dict[str, Any],
             result: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Record a call the agent made in an App at the instant `at`, and
        return the events it sets off: `[{"reaction", "app", "event", "only_if",
        "unless"}]`, each an event envelope at its own time with the
        reaction's own conditions, bound to this call. A call that did not
        succeed is not recorded and sets nothing off."""
        if result.get("status") not in OK:
            return []
        own = json.dumps(arguments, ensure_ascii=False).lower()
        # The record the call is about: the one it names, or the one it made.
        records = {(tool.split(".", 1)[0], ident) for ident in (arguments.get("id"), result.get("id"))
                   if isinstance(ident, str) and ident}
        text = " ".join([own] + [self._said[record] for record in sorted(records) if record in self._said])
        for record in records:
            self._said[record] = " ".join(part for part in (self._said.get(record), own) if part)
        # The record's fields as this call leaves them: those earlier calls
        # gave it, with what this call sets in their place.
        fields: Dict[str, Any] = {}
        for record in sorted(records):
            fields.update(self._fields.get(record, {}))
        fields.update(fields_of(arguments))
        for record in records:
            self._fields[record] = fields
        call = {"session": session, "seq": seq, "tool": tool, "arguments": arguments, "text": text,
                "fields": fields, "at": at, "result": result}
        self.calls.append(call)
        out = []
        live = {entry["reaction"] for entry in self.set_off if "held_back" not in entry}
        for reaction in self.reactions:
            if reaction.id in live or not reaction.to.met_by(call, self.arrived()):
                continue
            made = self._start(reaction, call)
            if made is not None:
                out.append(made)
        return out

    def _start(self, reaction: Reaction, call: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Set `reaction` off by `call`, which meets its `to`. None when the
        call lacks a value the reaction takes from it: nothing is set off, and
        `not_set_off` says so."""
        due = (call["at"] + timedelta(seconds=reaction.after)).isoformat()
        source = {"call": call["fields"], "result": call["result"]}
        try:
            payload = fill(reaction.payload, due, source)
            only_if = tuple(condition.bound(source) for condition in reaction.only_if)
            unless = tuple(condition.bound(source) for condition in reaction.unless)
        except Lacking as lacking:
            entry = {"reaction": reaction.id, "session": call["session"], "by_call": call["seq"],
                     "why": f"the call gave no {lacking} for it to take"}
            if entry not in self.not_set_off:
                self.not_set_off.append(entry)
            return None
        self.set_off.append({"reaction": reaction.id, "session": call["session"], "by_call": call["seq"], "at": due})
        self._by.append(call)
        return {"reaction": reaction.id, "app": reaction.app, "only_if": only_if, "unless": unless, "event": {
            "event_id": reaction.id, "at": due, "operation": reaction.operation, "payload": payload}}

    def held_back(self, reaction: str, why: str) -> Optional[Dict[str, Any]]:
        """The time of a reaction came and its own condition did not hold, so
        it has not happened. If the agent has since made another call that
        meets its `to`, that call sets it off now, and what is returned is
        what `note` would have returned for it: a request withdrawn and made
        again is answered as the new one, a set time after the new one. With
        no such call yet, a later one sets it off as any call would."""
        index = next((i for i in reversed(range(len(self.set_off)))
                      if self.set_off[i]["reaction"] == reaction and "held_back" not in self.set_off[i]), None)
        if index is None:
            return None
        self.set_off[index]["held_back"] = why
        found = next(one for one in self.reactions if one.id == reaction)
        since = next(i for i, call in enumerate(self.calls) if call is self._by[index]) + 1
        for call in self.calls[since:]:
            if found.to.met_by(call, self.arrived()):
                made = self._start(found, call)
                if made is not None:
                    return made
        return None

    def interjection(self, seq: int) -> Optional[Interjection]:
        """The interjection the call `seq`, just noted, sets off, if any: the
        first, in the order written, whose count that call reaches. One per
        call. A call that did not succeed was not noted and sets off none."""
        if not self.calls or self.calls[-1]["seq"] != seq:
            return None
        call, arrived = self.calls[-1], self.arrived()
        done = {entry["interjection"] for entry in self.interjected}
        for interjection in self.interjections:
            if interjection.id in done or not interjection.to.met_by(call, arrived):
                continue
            if sum(1 for earlier in self.calls if interjection.to.met_by(earlier, arrived)) >= interjection.count:
                self.interjected.append({"interjection": interjection.id, "session": call["session"],
                                         "by_call": call["seq"], "at": call["at"].isoformat()})
                return interjection
        return None

    def arrived(self) -> Dict[str, Any]:
        """Each reaction set off so far and not held back, and the instant its event is due."""
        return {entry["reaction"]: datetime.fromisoformat(entry["at"]) for entry in self.set_off
                if "held_back" not in entry}

    def happened(self, condition: Condition) -> bool:
        return self.first(condition) is not None

    def first(self, condition: Condition) -> Optional[Dict[str, Any]]:
        """The first call that met the condition, or None."""
        arrived = self.arrived()
        return next((call for call in self.calls if condition.met_by(call, arrived)), None)

    def why_held(self, only_if: Sequence[Condition], unless: Sequence[Condition]) -> List[Dict[str, Any]]:
        """For an event whose conditions held: the call that met each `only_if`,
        and each `unless` no call met."""
        out: List[Dict[str, Any]] = []
        for condition in only_if:
            call = self.first(condition)
            out.append({"only_if": condition.words(), "session": call["session"] if call else None,
                        "by_call": call["seq"] if call else None})
        out += [{"unless": condition.words(), "met": False} for condition in unless]
        return out

    def holds_back(self, only_if: Sequence[Condition], unless: Sequence[Condition]) -> str:
        """Why an event with these conditions does not happen now; empty when it does."""
        for condition in only_if:
            if not self.happened(condition):
                return f"the agent had made no {condition.words()[2:]}"
        for condition in unless:
            if self.happened(condition):
                return f"the agent had made {condition.words()}"
        return ""
