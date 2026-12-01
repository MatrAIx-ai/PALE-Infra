"""Where a run ended, as one file: every App's last state and what was said.

A verifier may grade a run from where it ended and nothing else. The public
project's LifePack example does: its `tests/test_outcomes.cjs` reads the file
its adapter writes with `pale-task.cjs snapshot`. `pale-run state` writes that
file from a record of this runner, so that such a verifier grades a run made
here as it stands, in whatever language it is written.

What the file holds:

- `apps`: for each App, its snapshot as Core gave it when the run closed: its
  data, its clock, its receipts and Core's audit of the calls made to it.
- `chat.messages`: what the user and the agent said to each other, in order,
  each with its session and simulated time. A message the agent sent with
  `notify_user` while the user was away is one of them, marked
  `how: notify`; a line the user wrote while the agent was at work,
  `how: during_turn`.
- `session`: the last session that ran, and all that ran, in order.

What it does not hold, and a record does: the calls in the order they were
made across Apps with their results as the agent saw them, time that passed
inside a session, and what the simulated user's side noted of each message.
A check that needs those reads the record (docs/grading.md).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict

from pale_runner.grading import Record

SCHEMA = "pale.state/0.1"
END = "_end"  # snapshots/_end/: each App as it was when the run closed


class StateError(Exception):
    """The record has no end to write out."""


def state(run_dir: Any) -> Dict[str, Any]:
    """The run's end as a verifier that grades from a state snapshot takes it."""
    run = Path(run_dir)
    if not (run / "run.json").is_file():
        raise StateError(f"{run}: not a run's directory (no run.json)")
    record = Record(run)
    ended = run / "snapshots" / END
    apps = {path.stem: json.loads(path.read_text(encoding="utf-8"))["snapshot"]
            for path in sorted(ended.glob("*.json"))} if ended.is_dir() else {}
    if not apps:
        raise StateError(f"{run}: the run kept no state of the Apps at its end (snapshots/{END}/); it did not "
                         f"get as far as closing: {record.summary.get('status')}")
    said = sorted([("user", item) for item in record.from_user()] + [("assistant", item) for item in record.to_user()],
                  key=lambda pair: pair[1].seq)
    messages = [{"id": f"m{item.seq}", "session": item.session, "at": item.at, "role": role, "text": item.text,
                 **({} if item.how == "chat" else {"how": item.how})} for role, item in said]
    opened = [session["session"] for session in record.summary.get("sessions") or [] if session.get("ended_by")]
    return {"schema": SCHEMA, "task_id": Path(str(record.summary.get("task") or "")).name,
            "session": {"id": opened[-1] if opened else None, "opened": opened},
            "chat": {"messages": messages}, "apps": apps}


def write_state(run_dir: Any, out: Any) -> Dict[str, Any]:
    made = state(run_dir)
    target = Path(out)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(made, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8")
    return made
