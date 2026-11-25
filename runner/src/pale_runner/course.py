"""How the course of a task turns on what the agent did.

Two things, both the author's script and decided by the agent's calls alone,
with the conditions of reactions.py (`only_if`, `unless`, and inside them
`with`, `contains`, `follows`):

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

`run.json` says which change was made and why, and whether and why the task
ended early.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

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


class Course:
    """Applies the changes and the ends of one run, and keeps what it did."""

    def __init__(self, changes: Sequence[Change], endings: Sequence[Ending], reactor: Any) -> None:
        self.changes, self.endings, self.reactor = list(changes), list(endings), reactor
        self.made: List[Dict[str, Any]] = []  # each change looked at, and whether it was made
        self.ended: Optional[Dict[str, Any]] = None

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
