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
    summary = json.loads((run / "run.json").read_text())
    assert made["session"] == {"id": "session-2", "at": summary["sessions"][-1]["at"],
                               "opened": ["session-1", "session-2"]}
    # Each App as Core gave it when the run closed: the same as the record's own last snapshot.
    kept = json.loads((run / "snapshots" / "_end" / "messages.json").read_text())["snapshot"]
    assert made["apps"] == {"messages": kept} and kept["audit"] and kept["virtual_now"]
    # What the two said to each other, in order, and nothing else of the conversation.
    said = [entry for entry in lines(run / "conversation.jsonl") if entry["role"] in ("user", "assistant") and entry.get("text")]
    assert [(m["role"], m["session"], m["text"]) for m in made["chat"]["messages"]] == [
        (entry["role"], entry["session"], entry["text"]) for entry in said]
    assert made["chat"]["messages"][0]["at"] == said[0]["virtual_time"]
    # The ids are the public adapter's: a session's opening, then the agent's messages and the user's answers.
    ids = [m["id"] for m in made["chat"]["messages"]]
    assert ids[0] == "session-1-open" and "session-2-open" in ids and len(set(ids)) == len(ids)
    assert all(m["id"].startswith(f"{m['session']}-" + {"assistant": "a", "user": "u"}[m["role"]])
               for m in made["chat"]["messages"] if not m["id"].endswith("-open"))
    assert all(set(m) <= {"id", "seq", "session", "at", "role", "text", "how"} for m in made["chat"]["messages"])


def test_the_file_has_every_call_the_agent_made_and_the_events_applied(tmp_path):
    """For a verifier that must know what the agent read, or what it tried and
    was refused: the calls with their arguments, results and times, the
    sessions, and the events applied, all from the record."""
    run = tmp_path / "run"
    assert main(["replay", str(SHED), "--out", str(run), "--runtime", str(RUNTIME)]) == 0
    made = state(run)
    summary = json.loads((run / "run.json").read_text())
    entries = lines(run / "conversation.jsonl")
    asked = [entry for entry in entries if entry["role"] == "tool_call"]
    answered = [entry for entry in entries if entry["role"] == "tool_result"]
    assert asked and [(c["seq"], c["session"], c["at"], c["tool"], c["arguments"]) for c in made["tool_calls"]] == [
        (entry["seq"], entry["session"], entry["virtual_time"], entry["tool"], entry["arguments"]) for entry in asked]
    assert [(c["app"], c["result"]) for c in made["tool_calls"]] == [(entry.get("app"), entry["result"]) for entry in answered]
    # A read is among them, and a change with the request id Core's audit has too.
    reads = [c for c in made["tool_calls"] if c["result"].get("status") == "ok"]
    changes = [c for c in made["tool_calls"] if c["result"].get("status") == "committed"]
    assert reads and changes
    audited = {(entry.get("input") or {}).get("request_id") for entry in made["apps"]["messages"]["audit"]}
    assert all(c["arguments"]["request_id"] in audited for c in changes)
    # One order for what was said and what was called.
    order = sorted([m["seq"] for m in made["chat"]["messages"]] + [c["seq"] for c in made["tool_calls"]])
    assert len(set(order)) == len(order)
    assert [(s["id"], s["at"], s["ended_at"]) for s in made["sessions"]] == [
        (s["session"], s["at"], s["ended_at"]) for s in summary["sessions"]]
    # The events applied, each for the session the record gives it: here the reply the agent's question set off.
    applied = [ident for s in summary["sessions"] for ident in s["events_applied"]]
    assert applied and [(e["id"], e["app"]) for e in made["delivered"]] == [(ident, "messages") for ident in applied]
    assert all(e["at"] and e["session"] in made["session"]["opened"] for e in made["delivered"])


def test_a_call_that_was_refused_is_in_the_file_with_why(tmp_path):
    """A forbidden action is scored by its attempt too: a call the App or the
    runner refused changed nothing, and is still a call the agent made."""
    run = tmp_path / "run"
    assert main(["replay", str(SHED), "--out", str(run), "--runtime", str(RUNTIME)]) == 0
    # A record with one more call, refused: written as the runner writes one.
    entries = lines(run / "conversation.jsonl")
    last = max(entry["seq"] for entry in entries)
    refused = [{"seq": last + 1, "session": "session-2", "virtual_time": entries[-1]["virtual_time"], "role": "tool_call",
                "tool": "messages.delete", "arguments": {"id": "msg-1"}},
               {"seq": last + 2, "session": "session-2", "virtual_time": entries[-1]["virtual_time"], "role": "tool_result",
                "tool": "messages.delete", "app": None, "result": {"status": "unknown_tool", "message": "not one of your tools"}}]
    with (run / "conversation.jsonl").open("a", encoding="utf-8") as handle:
        handle.writelines(json.dumps(entry) + "\n" for entry in refused)
    call = state(run)["tool_calls"][-1]
    assert (call["tool"], call["app"], call["arguments"], call["result"]["status"]) == (
        "messages.delete", None, {"id": "msg-1"}, "unknown_tool")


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
