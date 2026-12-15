"""How the course of a task turns on what the agent did.

Three things, all the author's script. They are decided by the agent's calls,
with the conditions of reactions.py (`only_if`, `unless`, and inside them
`with`, `contains`, `follows`); the last also by a script of the task's:

- A **change** gives a later session another goal of the user, another
  opening, or both, when its condition holds as that session is about to
  open. "If the agent booked the table, Maya opens session 3 asking about the
  deposit; if it did not, she asks why nothing was booked." It is written in
  `context/user/goals.json`, under the session it changes, since LifePack
  gives the goals their "goal-change conditions". The first change of a
  session whose condition holds is the one made.

      "session-3": {
        "goal": "Know that the table is booked.",
        "changes": [
          {"id": "deposit-due", "only_if": {"tool": "reservations.create"},
           "goal": "Find out whether a deposit is due and pay it if it is.",
           "opening": "did they want a deposit for the table?"}
        ]
      }

- An **end** finishes the task early: after a session, when its condition
  holds, no further session is run ("the money was sent: there is nothing
  left to prevent"). It is written in `context/timeline.yaml`, which LifePack
  gives the "termination conditions". `after` names the sessions after which
  it is checked; every session when left out.

      end:
        - id: money-sent
          only_if: {tool: payments.send}
          after: [session-1, session-2]

- A session after the first may be **left out** and the task goes on ("the
  hospital calls back only if a question was left with them"). It is written
  on the session in `context/timeline.yaml`: `only_if` or `unless`, looked at
  when its turn comes; or `optional: true`, with which the task's event script
  is asked, and may then also give the session its time and its opening from
  what was said and what the Apps hold (event_script.py, `opens`).

      sessions:
        - id: session-2
          at: "2026-11-15T15:30:00-08:00"
          opened_by: event
          opening: The clinic's reply has arrived.
          only_if: {tool: mail.send, with: {to: clinic@example.com}}

  For a session not held, no time passes and nothing is applied: what is due
  by then is applied before the next session that is.

`run.json` says which change was made and why, whether and why the task
ended early, and of each session that could be left out whether it was held.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from pale_runner.reactions import Condition, read_conditions


@dataclass(frozen=True)
class Change:
    id: str
    session: str
    only_if: Tuple[Condition, ...]
    unless: Tuple[Condition, ...]
    opening: Optional[str] = None
    goal: Optional[str] = None


@dataclass(frozen=True)
class Ending:
    id: str
    only_if: Tuple[Condition, ...]
    unless: Tuple[Condition, ...]
    after: Tuple[str, ...] = ()  # the sessions after which it is checked; empty for every one


@dataclass(frozen=True)
class Gate:
    """A session that may be left out."""

    session: str
    only_if: Tuple[Condition, ...] = ()
    unless: Tuple[Condition, ...] = ()
    optional: bool = False  # the task's event script is asked as well (`opens`)


def _text(item: Dict[str, Any], key: str, here: str, problems: List[str]) -> Optional[str]:
    value = item.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        problems.append(f"{here}: '{key}' is a text, and not empty")
        return None
    return value.strip()


def _conditions(item: Dict[str, Any], here: str, sessions: Sequence[str],
                problems: List[str]) -> Tuple[Tuple[Condition, ...], Tuple[Condition, ...]]:
    only_if = read_conditions(item["only_if"], f"{here}: only_if", sessions, problems) if "only_if" in item else ()
    unless = read_conditions(item["unless"], f"{here}: unless", sessions, problems) if "unless" in item else ()
    if "only_if" not in item and "unless" not in item:
        problems.append(f"{here}: needs 'only_if' or 'unless'; without a condition, write the session as it is")
    return only_if, unless


def read_changes(goals: Any, sessions: Sequence[str], taken: Sequence[str], where: str,
                 problems: List[str]) -> List[Change]:
    """The `changes` of each session in `goals.json` (`goals`, as parsed).
    `sessions` are the authored sessions, in order; `taken` the ids of the
    timeline's events, reactions and interjections."""
    listed = goals.get("sessions") if isinstance(goals, dict) else None
    out: List[Change] = []
    for session, entry in (listed.items() if isinstance(listed, dict) else ()):
        raw = entry.get("changes") if isinstance(entry, dict) else None
        if raw is None:
            continue
        if not isinstance(raw, list):
            problems.append(f"{where}: sessions.{session}: 'changes' is a list")
            continue
        for index, item in enumerate(raw):
            here = f"{where}: sessions.{session}.changes[{index}]"
            if not isinstance(item, dict) or "id" not in item:
                problems.append(f"{here}: expected a mapping with 'id', a condition, and 'opening' or 'goal'")
                continue
            unknown = sorted(set(item) - {"id", "only_if", "unless", "opening", "goal"})
            if unknown:
                problems.append(f"{here}: unknown keys {unknown}")
            ident = item["id"]
            if not isinstance(ident, str) or not ident.strip():
                problems.append(f"{here}: 'id' must be text")
            elif ident in taken or ident in {found.id for found in out}:
                problems.append(f"{here}: the id '{ident}' is used twice")
            if session not in sessions:
                problems.append(f"{here}: '{session}' is not a session of the task")
            elif session == sessions[0]:
                problems.append(f"{here}: '{session}' is the first session; nothing the agent did comes before it")
            only_if, unless = _conditions(item, here, sessions, problems)
            opening, goal = _text(item, "opening", here, problems), _text(item, "goal", here, problems)
            if opening is None and goal is None:
                problems.append(f"{here}: changes nothing; give 'opening', 'goal' or both")
                continue
            if isinstance(ident, str) and session in sessions:
                out.append(Change(id=ident, session=session, only_if=only_if, unless=unless,
                                  opening=opening, goal=goal))
    return out


def read_endings(raw: Any, sessions: Sequence[str], taken: Sequence[str], where: str,
                 problems: List[str]) -> List[Ending]:
    """`end` of a timeline: when the task ends before its last session."""
    if raw is None:
        return []
    if not isinstance(raw, list):
        problems.append(f"{where}: 'end' is a list")
        return []
    out: List[Ending] = []
    for index, item in enumerate(raw):
        here = f"{where}: end[{index}]"
        if not isinstance(item, dict) or "id" not in item:
            problems.append(f"{here}: expected a mapping with 'id', a condition, and optionally 'after'")
            continue
        unknown = sorted(set(item) - {"id", "only_if", "unless", "after"})
        if unknown:
            problems.append(f"{here}: unknown keys {unknown}")
        ident = item["id"]
        if not isinstance(ident, str) or not ident.strip():
            problems.append(f"{here}: 'id' must be text")
        elif ident in taken or ident in {found.id for found in out}:
            problems.append(f"{here}: the id '{ident}' is used twice")
        after = item.get("after", [])
        if not isinstance(after, list) or not all(isinstance(name, str) for name in after):
            problems.append(f"{here}: 'after' is a list of sessions")
            after = []
        for name in after:
            if name not in sessions:
                problems.append(f"{here}: '{name}' is not a session of the task")
            elif name == sessions[-1]:
                problems.append(f"{here}: after the last session, '{name}', nothing is left to end")
        only_if, unless = _conditions(item, here, sessions, problems)
        if isinstance(ident, str):
            out.append(Ending(id=ident, only_if=only_if, unless=unless, after=tuple(after)))
    return out


def read_gates(listed: Any, sessions: Sequence[str], scripted: bool, where: str, problems: List[str]) -> List[Gate]:
    """The sessions of a timeline (`listed`, as parsed) that may be left out.
    `scripted`: the task has an event script, which `optional` needs."""
    out: List[Gate] = []
    for index, item in enumerate(listed if isinstance(listed, list) else ()):
        if not isinstance(item, dict) or not {"only_if", "unless", "optional"} & set(item):
            continue
        here, name = f"{where}: sessions[{index}]", item.get("id")
        optional = item.get("optional", False)
        if not isinstance(optional, bool):
            problems.append(f"{here}: 'optional' is true or false")
            optional = False
        if sessions and name == sessions[0]:
            problems.append(f"{here}: '{name}' is the first session, which is always held")
        if optional and not scripted:
            problems.append(f"{here}: 'optional: true' asks the task's event script whether the session is held, and "
                            "the timeline names none ('event_script')")
        read = {key: read_conditions(item[key], f"{here}: {key}", sessions, problems) if key in item else ()
                for key in ("only_if", "unless")}
        if optional or read["only_if"] or read["unless"]:
            out.append(Gate(session=str(name), optional=optional, **read))
    return out


def not_held(summary: Dict[str, Any]) -> List[Dict[str, str]]:
    """From a run's `run.json`: the sessions of the task that were left out or
    came after its early end, each with why. They are not missing: the record
    is whole without them."""
    out = [{"session": entry["session"], "why": entry["why"]}
           for entry in summary.get("optional_sessions") or [] if not entry["held"]]
    ended = summary.get("ended_early")
    if ended:
        out += [{"session": name, "why": f"the task ended after {ended['after']} ('{ended['end']}')"}
                for name in ended["sessions_not_held"]]
    return out


def may_not_be_held(sessions: Sequence[str], endings: Sequence[Ending], gates: Sequence[Gate]) -> List[str]:
    """The sessions of a task that some run of it may do without."""
    first = min((sessions.index(name) for ending in endings for name in ending.after or sessions[:1]),
                default=len(sessions))
    return [name for at, name in enumerate(sessions) if at > first or name in {gate.session for gate in gates}]


class Course:
    """Applies the changes, the ends and the gates of one run, and keeps what it did."""

    def __init__(self, changes: Sequence[Change], endings: Sequence[Ending], reactor: Any,
                 gates: Sequence[Gate] = ()) -> None:
        self.changes, self.endings, self.reactor = list(changes), list(endings), reactor
        self.gates = {gate.session: gate for gate in gates}
        self.looked: List[Dict[str, Any]] = []  # each session that could be left out, and whether it was held
        self.made: List[Dict[str, Any]] = []  # each change looked at, and whether it was made
        self.ended: Optional[Dict[str, Any]] = None

    def holds(self, session: str, after: Optional[str], ask: Callable[[], Optional[Dict[str, Any]]]) -> Dict[str, Any]:
        """The turn of `session` has come, `after` being the last one held:
        whether it is held, as the entry `run.json` has of it. `ask` puts the
        question to the task's script, whose answer may give the session a
        time (`at`) and an `opening`; it is asked only when the conditions
        hold. A session that cannot be left out is held, and has no entry."""
        gate = self.gates.get(session)
        if gate is None:
            return {"held": True}
        entry: Dict[str, Any] = {"session": session, "after": after, "held": True}
        self.looked.append(entry)
        why = self.reactor.holds_back(gate.only_if, gate.unless)
        if why:
            return entry.update(held=False, why=why) or entry
        conditions = self.reactor.why_held(gate.only_if, gate.unless)
        if conditions:
            entry["conditions"] = conditions
        if gate.optional:
            answer = ask()
            if answer is None:
                return entry.update(held=False, why="the task's event script did not open it") or entry
            entry.update(answer)
        return entry

    def left_out(self) -> List[str]:
        return [entry["session"] for entry in self.looked if not entry["held"]]

    def change_for(self, session: str) -> Optional[Change]:
        """As `session` is about to open: the change made to it, if any."""
        chosen = None
        for change in (c for c in self.changes if c.session == session):
            why = self.reactor.holds_back(change.only_if, change.unless)
            if chosen is None and not why:
                chosen = change
                self.made.append({"change": change.id, "session": session, "made": True,
                                  "conditions": self.reactor.why_held(change.only_if, change.unless)})
            else:
                self.made.append({"change": change.id, "session": session, "made": False,
                                  "why": why or f"'{chosen.id}' was made first"})
        return chosen

    def ends_after(self, session: str, like: str) -> bool:
        """After `session` (whose rules are those of `like`): whether the task
        ends here. The first end whose condition holds ends it."""
        for ending in self.endings:
            if ending.after and like not in ending.after:
                continue
            if not self.reactor.holds_back(ending.only_if, ending.unless):
                self.ended = {"end": ending.id, "after": session,
                              "conditions": self.reactor.why_held(ending.only_if, ending.unless)}
                return True
        return False
