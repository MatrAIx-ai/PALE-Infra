"""What a run leaves behind, for grading and for anyone checking the run.

One directory per run:

    run.json             what was run, with which settings, and how it ended
    infra.jsonl          every Infra operation on an App: loads, events, clock
    conversation.jsonl   everything in the sessions, in order: what the user and
                         the agent said, each tool call with its full arguments
                         and full result, and what woke the agent
    model.jsonl          each thing the agent sent to its model and what came
                         back, as it was: instructions, input, tool
                         definitions, output. Absent when no model was the agent
    user.jsonl           the user simulator's own record (read by `pale-user review`)
    snapshots/<session>/<app>.json
                         each App's whole state after the session, as Core
                         holds it, with Core's audit of the calls made;
                         `snapshots/_loaded/` is the state before any session
    agent-state/         what the agent's own program kept in its folder
                         (PALE_AGENT_STATE), when it kept anything
    grade.json           the run graded against the task's rubric (grading.py)
    replay.json          for a replayed reference: what did not go as written

Core keeps only a few fields of a call's arguments in its audit and clears the
audit on reset, so the full calls are kept here and snapshots are taken before
anything is reset. Simulated time and real time are recorded side by side and
never mixed.
"""

from __future__ import annotations

import json
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional


def wall_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class Evidence:
    def __init__(self, out_dir: Any) -> None:
        self.dir = Path(out_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        # Also what was made from an earlier record here: its grade, its replay's findings.
        for name in ("infra.jsonl", "conversation.jsonl", "user.jsonl", "turns.jsonl", "model.jsonl", "memory.jsonl",
                     "run.json", "grade.json", "replay.json"):
            path = self.dir / name
            if path.exists():
                path.unlink()
        # Snapshots of an earlier run in the same directory would read as this run's.
        for name in ("snapshots", "agent-state", "screens"):
            old = self.dir / name
            if old.is_symlink():
                old.unlink()  # rmtree leaves a link, and what this run writes would go where it points
            else:
                shutil.rmtree(old, ignore_errors=True)
        self.user_log = self.dir / "user.jsonl"
        self._seq = 0
        self._written: Dict[str, int] = {}
        self.virtual: Optional[str] = None  # the timeline's current instant
        self.session: Optional[str] = None
        self._tools: Optional[str] = None  # the tool definitions last written to model.jsonl

    def _append(self, name: str, record: Dict[str, Any]) -> None:
        with (self.dir / name).open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        self._written[name] = self._written.get(name, 0) + 1

    def infra(self, record: Dict[str, Any]) -> None:
        # `for_session` is the session the operation prepares; None for the loads.
        self._append("infra.jsonl", {"wall_time": wall_now(), "for_session": self.session, **record})

    def item(self, role: str, **fields: Any) -> Dict[str, Any]:
        """One entry of a session. Returns it as it was written."""
        self._seq += 1
        record = {
            "seq": self._seq, "session": self.session, "virtual_time": self.virtual,
            "wall_time": wall_now(), "role": role, **fields,
        }
        self._append("conversation.jsonl", record)
        return record

    def turn(self, **fields: Any) -> None:
        """One try of one agent turn: its length and what it used. Kept apart
        from the conversation, which holds only what was said and done."""
        self._append("turns.jsonl", {"session": self.session, "virtual_time": self.virtual,
                                     "wall_time": wall_now(), **fields})

    def model(self, tools: Any = None, **fields: Any) -> None:
        """One exchange between the agent and its model. The tool definitions
        are long and seldom change, so an entry carries them only when they
        differ from those of the entry before it."""
        record = {"session": self.session, "virtual_time": self.virtual, "wall_time": wall_now(), **fields}
        listed = json.dumps(tools, ensure_ascii=False, sort_keys=True)
        if listed != self._tools:
            self._tools = listed
            record["tools"] = tools
        self._append("model.jsonl", record)

    def memory(self, record: Dict[str, Any]) -> None:
        """What the agent's memory stored, changed or gave back, when it says (memory/)."""
        self._append("memory.jsonl", {"session": self.session, "virtual_time": self.virtual,
                                      "wall_time": wall_now(), **record})

    def snapshot(self, session: str, app: str, snapshot: Dict[str, Any]) -> None:
        folder = self.dir / "snapshots" / session
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{app}.json").write_text(json.dumps(snapshot, ensure_ascii=False), encoding="utf-8")

    def finish(self, summary: Dict[str, Any]) -> None:
        # How many entries each file of the record was given, so that a file
        # that lost its end can be told from a whole one.
        summary["record"] = {name: self._written.get(name, 0)
                             for name in ("infra.jsonl", "conversation.jsonl", "turns.jsonl")}
        for name in ("model.jsonl", "memory.jsonl"):
            if self._written.get(name):
                summary["record"][name] = self._written[name]
        (self.dir / "run.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
