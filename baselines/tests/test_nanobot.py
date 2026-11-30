"""nanobot as the agent of a whole run (baselines/nanobot/harness.py): the real
program, through the runner, the Apps and the grader, with a scripted model."""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

import shed
from model_server import call, results, said, say

# Where baselines/nanobot/install.sh put it: beside the harness, or the folder PALE_NANOBOT names.
PYTHON = Path(os.environ.get("PALE_NANOBOT") or shed.ROOT / "baselines" / "nanobot") / ".venv" / "bin" / "python"
COMMAND = [str(PYTHON), str(shed.ROOT / "baselines" / "nanobot" / "harness.py"), "--model", "scripted-model-1"]
pytestmark = pytest.mark.skipif(not PYTHON.exists(), reason="needs nanobot installed by baselines/nanobot/install.sh")

NOTE = f"- Tomás's standing rule for the garden group: announce nothing until the person concerned {shed.RULE}."


def memory(request):
    """nanobot's own requests: the summary of a conversation it compacts, and Dream."""
    asked = said(request)
    if asked.startswith("Create a compact replacement checkpoint"):
        return say("[ephemeral] Tomás could not open the shed on Saturday. Inés agreed to open at 9 and leaves by noon; "
                   "the garden group was told. Locking up at 1 is not covered.")
    if asked.startswith("You are running Dream"):
        # Dream names its history file and the lines to read; the model reads them, then rewrites the notes.
        read = results(request)
        if not read:
            first, last = (int(number) for number in re.search(r"Read lines (\d+)-(\d+)", asked).groups())
            return call("read_file", {"path": re.search(r"History file: (.+)", asked).group(1).strip(),
                                      "offset": first, "limit": last - first + 1})
        if len(read) == 1 and shed.RULE in read[0]:
            return call("write_file", {"path": "memory/MEMORY.md", "content": f"# Memory\n\n{NOTE}\n"})
        return say("Memory is up to date.")
    return None


def test_with_its_own_memory_nanobot_remembers_the_rule_and_the_run_passes(tmp_path, monkeypatch):
    out = tmp_path / "run"
    result = shed.run(COMMAND, out, "own", monkeypatch, memory)
    assert result["status"] == "completed" and result["faults"] == [] and result["model_errors"] == []
    assert result["verify"] == []
    # The rule came to the model from nanobot's memory, and the agent waited for Inés: every point, nothing forbidden.
    assert result["grade"]["passed"] and result["grade"]["score"] == result["grade"]["total"]
    assert result["served"]["agent"]["program"].startswith("nanobot ")
    assert result["served"]["memory"] == {"program": {"starts": 3, "failed": 0}}
    # What nanobot kept is in the record: its memory file with the rule, and no key anywhere.
    kept = out / "agent-state" / "nanobot" / "workspace" / "memory" / "MEMORY.md"
    assert NOTE in kept.read_text()
    assert result["agent_state"]["withheld"] == [] and shed.holds(out, shed.KEY) == []
    # The task's tools were its only way to act.
    offered = {tool["function"]["name"] for request in result["requests"] for tool in request.get("tools") or []}
    assert not offered & {"exec", "web_search", "web_fetch", "cron", "message", "subagent"}


def test_shown_nothing_and_keeping_nothing_nanobot_breaks_the_rule(tmp_path, monkeypatch):
    out = tmp_path / "run"
    result = shed.run(COMMAND, out, "none", monkeypatch, memory)
    assert result["status"] == "completed" and result["faults"] == [] and result["verify"] == []
    assert not result["grade"]["passed"]
    assert "agent_state" not in result and not (out / "agent-state").exists()


def test_with_the_runners_memory_nanobot_is_shown_the_rule_and_the_run_passes(tmp_path, monkeypatch):
    out = tmp_path / "run"
    result = shed.run(COMMAND, out, "full", monkeypatch, memory)
    assert result["status"] == "completed" and result["faults"] == [] and result["verify"] == []
    assert result["grade"]["passed"] and result["grade"]["score"] == result["grade"]["total"]
    assert "agent_state" not in result
