"""`pale-run state`: where a run ended, as one file, for a verifier that grades
from a state snapshot and not from this runner's record (state.py)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from pale_runner.cli import main
from pale_runner.state import SCHEMA, StateError, state

from test_runner import RUNTIME, lines
from test_runner import pytestmark as needs_runtime  # noqa: F401

SHED = Path(__file__).resolve().parents[2] / "tasks" / "shed"


def test_the_end_of_a_run_is_every_apps_last_state_and_what_was_said(tmp_path, capsys):
    run, out = tmp_path / "run", tmp_path / "out" / "state.json"
    assert main(["replay", str(SHED), "--out", str(run), "--runtime", str(RUNTIME)]) == 0
    assert main(["state", str(run), "--out", str(out)]) == 0
    assert "the state of messages at the end of the run" in capsys.readouterr().out
    made = json.loads(out.read_text())
    assert (made["schema"], made["task_id"]) == (SCHEMA, "shed")
    assert made["session"] == {"id": "session-2", "opened": ["session-1", "session-2"]}
    # Each App as Core gave it when the run closed: the same as the record's own last snapshot.
    kept = json.loads((run / "snapshots" / "_end" / "messages.json").read_text())["snapshot"]
    assert made["apps"] == {"messages": kept} and kept["audit"] and kept["virtual_now"]
    # What the two said to each other, in order, and nothing else of the conversation.
    said = [entry for entry in lines(run / "conversation.jsonl") if entry["role"] in ("user", "assistant") and entry.get("text")]
    assert [(m["role"], m["session"], m["text"]) for m in made["chat"]["messages"]] == [
        (entry["role"], entry["session"], entry["text"]) for entry in said]
    assert made["chat"]["messages"][0]["at"] == said[0]["virtual_time"]
    assert all(set(m) <= {"id", "session", "at", "role", "text", "how"} for m in made["chat"]["messages"])


def test_a_folder_that_is_no_finished_run_has_no_end_to_write(tmp_path, capsys):
    with pytest.raises(StateError, match="not a run's directory"):
        state(tmp_path)
    (tmp_path / "run.json").write_text(json.dumps({"status": "failed", "task": "x", "sessions": []}))
    (tmp_path / "conversation.jsonl").write_text("")
    with pytest.raises(StateError, match="did not get as far as closing: failed"):
        state(tmp_path)
    with pytest.raises(SystemExit, match="did not get as far as closing"):
        main(["state", str(tmp_path), "--out", str(tmp_path / "state.json")])
    assert not (tmp_path / "state.json").exists()
