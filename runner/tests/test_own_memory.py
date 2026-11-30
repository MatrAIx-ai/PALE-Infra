"""`--memory own`: the memory an agent's own program keeps (memory/own.py). The
program has a folder for the run, is started once more after each
conversation, and what it kept is in the record. Run on the real runtime with
a stand-in that is such a program."""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest

from pale_user.schema import load_task
from pale_user.simulator import Simulator

from pale_runner.agent import ScriptedAgent
from pale_runner.cli import main
from pale_runner.harness import CommandAgent
from pale_runner.session import RunOptions, run_task
from pale_runner.timeline import load_world
from pale_runner.verify import verify

from test_runner import RUNTIME, lines
from test_runner import pytestmark as needs_runtime  # noqa: F401

HARNESS = [sys.executable, str(Path(__file__).resolve().parent / "remembering_harness.py")]
SHED = Path(__file__).resolve().parents[2] / "tasks" / "shed"  # one conversation before the task, two sessions


def _run(out, memory="own", agent=None):
    task = load_task(SHED)
    return run_task(task, load_world(SHED, task), agent or CommandAgent(HARNESS), Simulator(task), out, RUNTIME,
                    options=RunOptions(memory=memory), echo=lambda line: None)


def _said(out):
    return [item["text"] for item in lines(out / "conversation.jsonl") if item["role"] == "assistant"]


def test_the_program_keeps_its_own_memory_through_a_run_and_it_is_in_the_record(tmp_path):
    out = tmp_path / "run"
    result = _run(out)
    assert result["status"] == "completed" and result["faults"] == []
    assert result["options"]["memory"] == "own"
    # The conversation from before the task reaches the program as every later one does: when it has ended.
    said = _said(out)
    assert said[0] == "I remember 1: february-rule. Shown of earlier conversations: 0."
    assert said[-1].startswith("I remember 2: february-rule, session-1.")
    # Each start after a conversation is in memory.jsonl with what it used and what the folder then held.
    starts = [entry for entry in lines(out / "memory.jsonl") if entry["operation"] == "after_session"]
    assert [entry["session"] for entry in starts] == ["february-rule", "session-1", "session-2"]
    assert all(entry["usage"] == {"input_tokens": 7, "output_tokens": 1} for entry in starts)
    kept = (out / "agent-state" / "memory.jsonl").read_bytes()
    assert starts[-1]["state"] == [{"path": "memory.jsonl", "bytes": len(kept),
                                    "sha256": hashlib.sha256(kept).hexdigest()}]
    assert [json.loads(line)["session"] for line in kept.splitlines()] == ["february-rule", "session-1", "session-2"]
    # The program was given the conversation whole, and no tools.
    assert all(json.loads(line)["tools"] == 0 for line in kept.splitlines())
    assert json.loads(kept.splitlines()[0])["said"]  # what the person said before the task
    assert result["agent_state"] == {"folder": "agent-state", "files": 1, "withheld": []}
    assert result["served"]["memory"] == {"program": {"starts": 3, "failed": 0}}
    # A start after a conversation is not one of the session's turns.
    assert all("after" not in json.dumps(turn) for turn in lines(out / "turns.jsonl"))
    assert [problem for check in verify(out) for problem in check.problems] == []


def test_a_run_starts_with_nothing_of_another_run(tmp_path):
    agent = CommandAgent(HARNESS)  # one agent, two runs, as a batch makes them
    for name in ("one", "two"):
        _run(tmp_path / name, agent=agent)
        assert _said(tmp_path / name)[0].startswith("I remember 1: february-rule.")


def test_with_another_memory_the_program_is_not_started_after_a_conversation(tmp_path):
    out = tmp_path / "run"
    result = _run(out, memory="full")
    # It is shown the earlier conversations by the runner, and has kept nothing of its own.
    assert _said(out)[0] == "I remember 0: nothing. Shown of earlier conversations: 1."
    assert "agent_state" not in result and not (out / "agent-state").exists()
    assert not (out / "memory.jsonl").exists() or all(
        entry.get("operation") != "after_session" for entry in lines(out / "memory.jsonl"))


def test_no_tool_can_be_called_after_a_conversation(tmp_path, monkeypatch):
    monkeypatch.setenv("REMEMBER_CALL", "messages__send")
    out = tmp_path / "run"
    result = _run(out)
    assert result["faults"] == []
    tried = json.loads((out / "agent-state" / "after-call.json").read_text())
    assert tried["listed"] == []
    assert json.loads(tried["answer"]["content"][0]["text"])["status"] == "session_over" and tried["answer"]["isError"]
    # Nothing of it reached an App or the conversation.
    assert not any(item["role"] == "tool_call" for item in lines(out / "conversation.jsonl"))
    assert [problem for check in verify(out) for problem in check.problems] == []


def test_a_start_that_fails_is_a_fault_of_the_run(tmp_path, monkeypatch):
    monkeypatch.setenv("REMEMBER_FAIL", "session-1")
    out = tmp_path / "run"
    result = _run(out)
    assert result["faults"] == ["memory:after_session_error: 1 of 3 starts failed"]
    failed = [entry for entry in lines(out / "memory.jsonl") if entry.get("error")]
    assert [entry["session"] for entry in failed] == ["session-1"] and "status 3" in failed[0]["error"]
    # The run went on, with what the program had.
    assert _said(out)[-1].startswith("I remember 1: february-rule.")
    assert result["served"]["memory"] == {"program": {"starts": 3, "failed": 1}}


def test_a_file_that_holds_a_key_is_not_put_in_the_record(tmp_path, monkeypatch):
    monkeypatch.setenv("SOME_SERVICE_API_KEY", "sk-not-a-real-key-0123456789")
    monkeypatch.setenv("REMEMBER_KEY", "SOME_SERVICE_API_KEY")
    out = tmp_path / "run"
    result = _run(out)
    assert result["agent_state"] == {"folder": "agent-state", "files": 1, "withheld": ["config/settings.json"]}
    assert not (out / "agent-state" / "config").exists()
    for path in out.rglob("*"):
        assert path.is_dir() or b"sk-not-a-real-key" not in path.read_bytes(), path


def test_own_is_for_an_agent_with_a_program_of_its_own(tmp_path, capsys):
    with pytest.raises(ValueError, match="exec:<command>"):
        _run(tmp_path / "run", agent=ScriptedAgent({}))
    assert not (tmp_path / "run").exists()  # said before anything was started or written
    with pytest.raises(SystemExit, match="every --agent must be exec:"):
        main(["batch", str(SHED), "--agent", "scripted", "--memory", "own", "--out", str(tmp_path / "batch")])
