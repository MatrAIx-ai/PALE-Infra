"""`--memory own`: the memory an agent's own program keeps (memory/own.py). The
program has a folder for the run, is started once more after each
conversation, and what it kept is in the record. Run on the real runtime with
a stand-in that is such a program."""

from __future__ import annotations

import hashlib
import json
import os
import stat
import sys
from pathlib import Path

import pytest

from pale_user.schema import load_task
from pale_user.simulator import Simulator

from pale_runner.agent import ScriptedAgent
from pale_runner.cli import main
from pale_runner import harness, relay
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


def test_a_start_that_fails_stops_the_run(tmp_path, monkeypatch):
    monkeypatch.setenv("REMEMBER_FAIL", "session-1")
    out = tmp_path / "run"
    result = _run(out)
    assert result["faults"] == ["memory:after_session_error: 1 of 2 starts failed"]
    assert result["status"] == "stopped" and "in session-1, the agent's memory failed" in result["problem"]
    failed = [entry for entry in lines(out / "memory.jsonl") if entry.get("error")]
    assert [entry["session"] for entry in failed] == ["session-1"] and "status 3" in failed[0]["error"]
    # No later session is held without what the program should have kept.
    assert [s["session"] for s in result["sessions"]] == ["session-1"] and result["sessions_not_run"] == ["session-2"]
    assert result["served"]["memory"] == {"program": {"starts": 2, "failed": 1}}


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


def _folder(tmp_path):
    folder = tmp_path / "around" / "state"
    folder.mkdir(parents=True)
    return folder


def test_a_link_in_the_programs_folder_is_named_and_never_followed(tmp_path):
    # The runner may be root and the program not: a link could name what the program cannot read.
    secret = tmp_path / "answers"
    secret.mkdir()
    (secret / "rubric.yaml").write_text("the answers")
    folder = _folder(tmp_path)
    (folder / "notes.md").write_text("mine")
    (folder / "to-a-file").symlink_to(secret / "rubric.yaml")
    (folder / "to-a-folder").symlink_to(secret)
    os.mkfifo(folder / "a-pipe")  # reading it would wait for ever
    listed = harness.state_files(folder)
    assert [(entry["path"], entry.get("link")) for entry in listed] == [
        ("notes.md", None), ("to-a-file", str(secret / "rubric.yaml")), ("to-a-folder", str(secret))]
    kept = harness.keep_state(folder, tmp_path / "record" / "agent-state")
    assert kept == {"folder": "agent-state", "files": 1, "withheld": [], "links": 2}
    assert sorted(path.name for path in (tmp_path / "record").rglob("*")) == ["agent-state", "notes.md"]
    # The folder itself put aside for a link to another: nothing is read through it.
    folder.rename(tmp_path / "moved")
    folder.symlink_to(secret)
    assert harness.state_files(folder) == [] and harness.keep_state(folder, tmp_path / "record2") is None


def test_the_programs_folder_is_in_a_folder_that_stays_the_runners(tmp_path, monkeypatch):
    # Its user could move a folder of its own in /tmp away and put a link in its place.
    monkeypatch.setenv("PALE_TURN_DIR", str(tmp_path))
    monkeypatch.setenv("PALE_TURN_OWNER", f"{os.getuid()}:{os.getgid()}")
    folder = relay.state_folder()
    assert folder.name == "state" and folder.is_dir() and folder.parent.parent == tmp_path
    assert stat.S_IMODE(folder.parent.stat().st_mode) == 0o711
    agent = CommandAgent(HARNESS)
    agent._state = folder
    (folder / "notes.md").write_text("mine")
    assert agent.finish(tmp_path / "record")["files"] == 1 and not folder.parent.exists()


def test_a_folder_too_large_for_a_record_is_kept_up_to_the_limit_and_the_rest_named(tmp_path, monkeypatch):
    folder = _folder(tmp_path)
    for name, size in (("a.bin", 600), ("b.bin", 600), ("c.txt", 100)):
        (folder / name).write_bytes(b"x" * size)
    monkeypatch.setattr(harness, "STATE_LIMIT", 1000)
    monkeypatch.setattr(harness, "_CHUNK", 64)  # read in pieces
    kept = harness.keep_state(folder, tmp_path / "agent-state")
    assert kept == {"folder": "agent-state", "files": 2, "withheld": [], "too_large": ["b.bin"]}
    assert harness.state_files(tmp_path / "agent-state") == [entry for entry in harness.state_files(folder)
                                                             if entry["path"] != "b.bin"]


def test_a_key_is_found_in_a_file_wherever_it_lies_and_in_a_files_name(tmp_path, monkeypatch):
    key = "sk-not-a-real-key-0123456789"
    monkeypatch.setenv("SOME_SERVICE_API_KEY", key)
    monkeypatch.setattr(harness, "_CHUNK", 64)
    folder = _folder(tmp_path)
    (folder / "across-two-pieces.log").write_text("x" * 50 + key + "y" * 200)  # the key lies over the 64th byte
    (folder / f"token-{key}.txt").write_text("named after it")
    (folder / "points-at-it").symlink_to(f"/keys/{key}")
    (folder / "plain.md").write_text("nothing to hide")
    listed = harness.state_files(folder)
    assert [entry["path"] for entry in listed] == ["across-two-pieces.log", "plain.md"]
    # Nothing made from the key is written down, its file's SHA-256 included.
    assert listed[0] == {"path": "across-two-pieces.log", "bytes": 250 + len(key), "holds_key": True}
    kept = harness.keep_state(folder, tmp_path / "agent-state")
    assert kept == {"folder": "agent-state", "files": 1, "withheld": ["across-two-pieces.log"]}
    assert [path.name for path in (tmp_path / "agent-state").iterdir()] == ["plain.md"]


def test_a_record_folder_with_a_link_where_the_state_goes_is_not_written_through(tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    out = tmp_path / "run"
    out.mkdir()
    (out / "agent-state").symlink_to(elsewhere)
    result = _run(out)
    assert result["agent_state"]["files"] == 1 and (out / "agent-state").is_dir()
    assert not (out / "agent-state").is_symlink() and list(elsewhere.iterdir()) == []


def test_a_file_that_changes_while_it_is_kept_is_not_in_the_record(tmp_path, monkeypatch):
    # Listed and looked through for keys, then written again by a program still at work.
    folder = _folder(tmp_path)
    (folder / "notes.md").write_text("as listed")
    (folder / "plain.md").write_text("as listed")
    listing = harness.state_files

    def then_changed(given):
        listed = listing(given)
        (folder / "notes.md").write_text("written again")
        return listed

    monkeypatch.setattr(harness, "state_files", then_changed)
    kept = harness.keep_state(folder, tmp_path / "agent-state")
    assert kept == {"folder": "agent-state", "files": 1, "withheld": ["notes.md"]}
    assert [path.name for path in (tmp_path / "agent-state").iterdir()] == ["plain.md"]


def test_a_run_keeps_its_record_whatever_goes_wrong_with_the_programs_folder(tmp_path, monkeypatch):
    def broken(folder, target):
        raise RuntimeError("something no one foresaw")

    monkeypatch.setattr(harness, "keep_state", broken)
    out = tmp_path / "run"
    result = _run(out)
    assert result["faults"] == ["agent_state_not_kept: RuntimeError"] and "agent_state" not in result
    assert json.loads((out / "run.json").read_text())["faults"] == result["faults"]
