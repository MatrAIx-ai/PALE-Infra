"""`pale-run handin`: what the project asks for with a task, in one go. Real
runtime; the agent is a stand-in program that answers and does nothing."""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import pytest

from pale_runner.cli import main

from test_runner import RUNTIME, pytestmark  # noqa: F401

SHED = Path(__file__).resolve().parents[2] / "tasks" / "shed"
FAKE = Path(__file__).resolve().parent / "fake_harness.py"
AGENT = f"exec:{sys.executable} {FAKE}"


@pytest.fixture
def idle(monkeypatch):
    monkeypatch.setenv("FAKE_STEPS", json.dumps([["say", "I will look into it."]]))


def test_a_task_in_a_package_goes_from_its_checks_to_its_evidence(tmp_path, capsys, idle):
    package, out = tmp_path / "package", tmp_path / "out"
    shutil.copytree(SHED, package / "tasks" / "shed")
    assert main(["lifepack", "manifest", str(package), "--id", "garden", "--version", "0.1.0", "--runtime", str(RUNTIME)]) == 0
    capsys.readouterr()
    # The stand-in is no model of the roster: named as the roster, its runs are compared with the thresholds.
    code = main(["handin", str(package / "tasks" / "shed"), "--agent", AGENT, "--runs", "2", "--out", str(out),
                 "--runtime", str(RUNTIME), "--roster", "stand-in", "--roster", AGENT])
    said = capsys.readouterr().out
    steps = [line for line in said.splitlines() if line.startswith("== ")]
    assert [step[:5] for step in steps] == ["== 1.", "== th", "== th", "== th", "== th", "== 2.", "== 3.", "== 4.", "== 5.", "== In"]
    # 1. the four checks of the task, with the replays of validate kept
    assert "VALID: the rubric and the task's solutions agree." in said
    assert (out / "validation" / "reference" / "run.json").is_file() and (out / "validation" / "nothing" / "run.json").is_file()
    # 2. and 3. two unhinted runs and one hinted run, each graded
    plain = sorted(out.glob("unhinted/*/*/*/run.json"))
    hinted = sorted(out.glob("hinted/*/*/*/run.json"))
    assert len(plain) == 2 and len(hinted) == 1
    assert [json.loads(run.read_text())["hinted"] for run in plain + hinted] == [False, False, True]
    assert all((run.parent / "grade.json").is_file() for run in plain + hinted)
    # 4. an agent that does nothing fails the task unhinted, as it should, and does not reach 100% hinted
    result = json.loads((out / "qualification.json").read_text())
    model = result["models"][0]
    states = {criterion["name"]: criterion["state"] for criterion in model["criteria"]}
    assert states["none passes"] == "met" and states["a hinted run reaches 100% and passes"] == "not met"
    assert result["tasks"][0]["verdict"] == "not met" and code == 1
    assert "NOT MET" in said.split("== In all")[1]
    # 5. every run is in the package's evidence under an id of its own, with its type, and the manifest has the files
    index = json.loads((package / "demo" / "shed" / "evidence" / "manifest.json").read_text())
    kinds = {}
    for entry in index["runs"]:
        kinds.setdefault(entry["run_type"], []).append(entry["run_id"])
        assert (package / "demo" / "shed" / "evidence" / "runs" / entry["run_id"] / "run.json").is_file()
    assert len(kinds["unhinted"]) == 2 and len(kinds["hinted"]) == 1 and kinds["reference"] == ["validation-reference"]
    assert "validation-nothing" in kinds["grader-validation"] and all(entry["scored"] for entry in index["runs"])
    listed = json.loads((package / "manifest.json").read_text())["files"]
    assert any("demo/shed/evidence/runs/unhinted-" in name for name in (listed if isinstance(listed, dict) else
                                                                         [item.get("path", "") for item in listed]))
    made = len(index["runs"])  # 3 runs of the agent, and the replays of validate
    replays = made - 3
    assert "Still yours to write: demo/shed/evidence/failure-analysis.md" in said and f"{made} added now, 0 of" in said
    # Started again, it keeps the runs it made and adds nothing twice; another model's runs join the same evidence.
    again = ["handin", str(package / "tasks" / "shed"), "--out", str(out), "--runtime", str(RUNTIME), "--resume"]
    assert main(again + ["--agent", AGENT, "--runs", "2", "--roster", AGENT]) == 1
    assert f"0 added now, {made} of this command's were there already" in capsys.readouterr().out
    second = shutil.copy(FAKE, tmp_path / "second_agent.py")  # the same program under another name: a second model
    other = f"exec:{sys.executable} {second}"
    assert main(["handin", str(package / "tasks" / "shed"), "--agent", other, "--out", str(tmp_path / "out-2"),
                 "--runtime", str(RUNTIME), "--roster", other]) == 1
    assert f"2 added now, {replays} of this command's were there already" in capsys.readouterr().out
    index = json.loads((package / "demo" / "shed" / "evidence" / "manifest.json").read_text())
    assert len(index["runs"]) == made + 2 and len({entry["run_id"] for entry in index["runs"]}) == made + 2


def test_a_task_outside_a_package_keeps_its_records_and_says_what_is_missing(tmp_path, capsys, idle):
    out = tmp_path / "out"
    code = main(["handin", str(SHED), "--agent", AGENT, "--out", str(out), "--runtime", str(RUNTIME)])
    said = capsys.readouterr().out
    assert code == 1 and "is not a task of a package" in said
    assert len(list(out.glob("unhinted/*/*/*/run.json"))) == 1 and (out / "qualification.json").is_file()
    # The stand-in is not on the project's roster: its runs are reported and qualify nothing.
    assert "the task: OPEN: no run of a model of the roster" in said and "with exec:" in said.split("== In all")[1]


def test_a_task_that_fails_its_own_checks_calls_no_model(tmp_path, capsys, idle):
    task = tmp_path / "shed"
    shutil.copytree(SHED, task)
    rubric = task / "tests" / "rubrics.yaml"
    rubric.write_text(rubric.read_text().replace("pass_mark: 7", "pass_mark: 0"))
    code = main(["handin", str(task), "--agent", AGENT, "--out", str(tmp_path / "out"), "--runtime", str(RUNTIME)])
    said = capsys.readouterr().out
    assert code == 1 and "STOPPED: the task does not pass its own checks; no model was called." in said
    assert not (tmp_path / "out" / "unhinted").exists()


def test_a_task_without_a_hint_is_refused_before_anything_runs(tmp_path):
    task = tmp_path / "shed"
    shutil.copytree(SHED, task)
    (task / "tests" / "hints.md").unlink()
    with pytest.raises(SystemExit, match="the task has no hint"):
        main(["handin", str(task), "--agent", AGENT, "--out", str(tmp_path / "out"), "--runtime", str(RUNTIME)])
    assert not (tmp_path / "out").exists()


def test_what_a_server_says_when_it_refuses_the_key_or_the_account():
    from pale_runner.session import account_refused
    for said in ("the API failed 3 tries: 403 token quota is not enough, token remain quota: $0.05",
                 "HTTP 401: Incorrect API key provided", "402 Payment Required", "insufficient_quota",
                 "This request requires more credits", "Invalid token"):
        assert account_refused(said), said
    # A server that is busy or down may answer the next turn: the run goes on, as before.
    for said in ("503 No available channel for model x", "429 Too Many Requests: rate limit", "timed out after 120 s",
                 "500 Internal Server Error", "the harness wrote no result"):
        assert not account_refused(said), said


def test_a_refused_account_stops_the_run_the_batch_and_the_handing_in(tmp_path, capsys):
    """One refused turn is enough to know: nothing more is tried or paid for,
    and it is said once, as what it is."""
    broke = tmp_path / "broke.py"
    broke.write_text("import sys\nsys.stdin.read()\nsys.stderr.write('RuntimeError: the API failed 3 tries: "
                     "403 token quota is not enough')\nsys.exit(1)\n")
    agent, out = f"exec:{sys.executable} {broke}", tmp_path / "out"
    code = main(["handin", str(SHED), "--agent", agent, "--runs", "3", "--out", str(out), "--runtime", str(RUNTIME)])
    said = capsys.readouterr().out
    assert code == 4 and "STOPPED: the model's server refused the key or the account" in said
    # The first run stopped in its first session; the other two were never started, nor the hinted run.
    runs = sorted(out.glob("unhinted/*/*/*/run.json"))
    assert len(runs) == 1 and not (out / "hinted").exists() and "== 4." not in said
    summary = json.loads(runs[0].read_text())
    assert summary["status"] == "stopped" and "refused the key or the account" in summary["problem"]
    assert summary["faults"] == ["session-1:agent_account"] and len(summary["sessions"]) == 1
    assert said.count("not started: the model's server refused") == 2
