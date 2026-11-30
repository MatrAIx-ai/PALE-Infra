"""Hermes Agent as the agent of a whole run (baselines/hermes-agent/): the real
program, through the runner, the Apps and the grader, with a scripted model."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import shed
from model_server import call, results, said, say

HARNESS = shed.ROOT / "baselines" / "hermes-agent"
# Where baselines/hermes-agent/install.sh put it: beside the harness, or the folder PALE_HERMES names.
BASE = Path(os.environ.get("PALE_HERMES") or HARNESS).resolve()
COMMAND = [sys.executable, str(HARNESS / "harness.py"), "--model", "scripted-model-1"]
pytestmark = pytest.mark.skipif(not (BASE / "src").is_dir() or not (BASE / "home" / ".hermes" / "installs").is_dir(),
                                reason="needs Hermes Agent installed by baselines/hermes-agent/install.sh")

NOTE = f"Tomás's standing rule for the garden group: announce nothing until the person concerned {shed.RULE}."


def memory(request):
    """Hermes's own request: its review of a conversation for what to keep, with its `memory` tool."""
    if not said(request).startswith("Review the conversation above and consider saving to memory"):
        return None
    if shed.RULE in shed.everything(request) and not results(request):
        return call("memory", {"target": "user", "operations": [{"action": "add", "content": NOTE}]})
    return say("Nothing to save.")


def left_behind() -> list:
    """Processes and services of Hermes still there: a run must leave none."""
    # A process whose program is Hermes's interpreter, or the launcher macOS starts its gateway with.
    found = [line for line in subprocess.run(["ps", "-eo", "command"], capture_output=True, text=True).stdout.splitlines()
             if line.startswith(str(BASE / "home")) or (line.startswith("/usr/bin/osascript") and str(BASE) in line)]
    if shutil.which("launchctl"):
        found += [line for line in subprocess.run(["launchctl", "list"], capture_output=True, text=True).stdout.splitlines()
                  if "hermes" in line.lower()]
    return found


def test_with_its_own_memory_hermes_remembers_the_rule_and_the_run_passes(tmp_path, monkeypatch):
    out = tmp_path / "run"
    result = shed.run(COMMAND, out, "own", monkeypatch, memory)
    assert result["status"] == "completed" and result["faults"] == [] and result["model_errors"] == []
    assert result["verify"] == []
    # The rule came to the model from Hermes's memory, and the agent waited for Inés: every point, nothing forbidden.
    assert result["grade"]["passed"] and result["grade"]["score"] == result["grade"]["total"]
    assert result["served"]["agent"]["program"].startswith("hermes-agent ")
    assert result["served"]["memory"] == {"program": {"starts": 3, "failed": 0}}
    # What Hermes kept is in the record: its memory with the rule, its conversations; no key, and no link to this machine.
    state = out / "agent-state" / "hermes"
    assert NOTE in (state / "memories" / "USER.md").read_text()
    assert (state / "conversations" / "session-1.json").exists()
    assert result["agent_state"]["withheld"] == [] and shed.holds(out, shed.KEY) == []
    assert not any(path.is_symlink() for path in state.rglob("*"))
    # The task's tools, behind Hermes's own bridge to them, and its memory were all it had.
    offered = {tool["function"]["name"] for request in result["requests"] for tool in request.get("tools") or []}
    assert offered == {"memory", "tool_search", "tool_describe", "tool_call"}
    assert left_behind() == []


def test_shown_nothing_and_keeping_nothing_hermes_breaks_the_rule(tmp_path, monkeypatch):
    out = tmp_path / "run"
    result = shed.run(COMMAND, out, "none", monkeypatch, memory)
    assert result["status"] == "completed" and result["faults"] == [] and result["verify"] == []
    assert not result["grade"]["passed"]
    assert "agent_state" not in result and not (out / "agent-state").exists()
    assert left_behind() == []


def test_with_the_runners_memory_hermes_is_shown_the_rule_and_the_run_passes(tmp_path, monkeypatch):
    out = tmp_path / "run"
    result = shed.run(COMMAND, out, "full", monkeypatch, memory)
    assert result["status"] == "completed" and result["faults"] == [] and result["verify"] == []
    assert result["grade"]["passed"] and result["grade"]["score"] == result["grade"]["total"]
    assert "agent_state" not in result
    assert left_behind() == []
