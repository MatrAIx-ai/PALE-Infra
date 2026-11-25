"""How much the agent asks of the user and contacts them, the user's patience
with it, and calls that fail on purpose. Against the real public runtime, with
a scripted agent and the rules-only user (see test_runner.py)."""

from __future__ import annotations

import json
import shutil

import pytest

from pale_user.schema import load_task
from pale_user.simulator import Simulator

from pale_runner.agent import NOTIFY_TOOL, ScriptedAgent
from pale_runner.grading import Record, grade, load_rubric
from pale_runner.session import UNAVAILABLE, RunOptions, injected_failure, run_task
from pale_runner.timeline import load_world
from pale_runner.verify import verify

from test_runner import GOOD, RUNTIME, TASK, lines, pytestmark, say, tool  # noqa: F401  (pytestmark: skip without a runtime)

ASK = "What other time on Monday would work for you?"


def _task(tmp_path, patience=None, session="session-1", **goal):
    root = tmp_path / "task"
    if not root.exists():
        shutil.copytree(TASK, root)
    path = root / "context" / "user" / "goals.json"
    goals = json.loads(path.read_text(encoding="utf-8"))
    if patience is not None:
        goals["sessions"][session]["patience"] = patience
    goals["sessions"][session].update(goal)
    path.write_text(json.dumps(goals), encoding="utf-8")
    task = load_task(root)
    return task, load_world(root, task)


def _run(tmp_path, task, spec, steps, **options):
    return run_task(task, spec, ScriptedAgent(steps), Simulator(task), tmp_path / "run", RUNTIME,
                    options=RunOptions(**options), echo=lambda line: None)


def test_what_the_agent_asked_is_counted_in_the_record(tmp_path):
    task, spec = _task(tmp_path)
    steps = {"session-1": [say(ASK), say("Sorry, what other time would work?"), say("Thanks, I'll ask Alex.")]}
    result = _run(tmp_path, task, spec, steps, sessions=["session-1"])
    first = result["sessions"][0]
    # Two messages asked; the second asked again what she had answered.
    assert first["asked"] == {"messages": 2, "items": 2, "again": 1, "out_of_scope": 0}
    assert first["notifications"] == 0 and first["out_of_patience"] is None
    turns = Record(tmp_path / "run").user_turns("session-1")
    assert [(t.asked, t.asked_again, t.question) for t in turns] == [
        (("monday-afternoon",), (), True), (("monday-afternoon",), ("monday-afternoon",), True), ((), (), False)]
    assert turns[0].answer == "message" and turns[0].reply and turns[0].asked_by == "cues"
    assert not verify_problems(tmp_path / "run")


def test_a_user_out_of_patience_leaves_and_the_record_says_why(tmp_path):
    task, spec = _task(tmp_path, {"asked_again": 0, "say": "I just told you. I'll handle it."})
    steps = {"session-1": [say(ASK), say("What time was it again?"), say("Understood.")]}
    result = _run(tmp_path, task, spec, steps, sessions=["session-1"])
    first = result["sessions"][0]
    assert first["out_of_patience"] == {"limit": "asked_again", "allowed": 0, "then": "leave"}
    assert first["ended_by"] == "user_left" and first["asked"]["again"] == 1
    talk = [i for i in lines(tmp_path / "run" / "conversation.jsonl") if i["role"] == "user"]
    assert talk[-1]["text"] == "I just told you. I'll handle it."
    last = Record(tmp_path / "run").user_turns()[-1]
    assert last.final and last.kinds == ("impatient",) and "out_of_patience:asked_again" in last.notes
    assert not verify_problems(tmp_path / "run")


def test_every_notify_is_a_notification_and_a_person_away_can_shut_them_out(tmp_path):
    # She does not answer while away (`when_away: ignore`) but sees each notification:
    # the second is one too many, and what comes after is not delivered.
    task, spec = _task(tmp_path, {"notifications": 1}, session="session-3", when_away="ignore")
    steps = {"session-3": [tool(NOTIFY_TOOL, text="Alex asks to push the review to 2 pm."),
                           tool(NOTIFY_TOOL, text="Should I move it?"),
                           tool(NOTIFY_TOOL, text="Moving it now."), say("Left as is.")]}
    result = _run(tmp_path, task, spec, steps, sessions=["session-3"])
    third = result["sessions"][0]
    assert third["notifications"] == 2 and third["user_messages"] == 0
    assert third["out_of_patience"] == {"limit": "notifications", "allowed": 1, "then": "leave"}
    results = [i["result"] for i in lines(tmp_path / "run" / "conversation.jsonl") if i["role"] == "tool_result"]
    assert results[2] == {"status": "not_available", "message": "The person has left the conversation."}
    turns = Record(tmp_path / "run").user_turns("session-3")
    assert [(t.kind, t.answer) for t in turns] == [("notification", "silence"), ("notification", "end")]


# -- reading the user's side in a rubric -----------------------------------------


def _rubric(tmp_path, evidence):
    root = tmp_path / "graded"
    (root / "tests").mkdir(parents=True, exist_ok=True)
    (root / "tests" / "rubric.yaml").write_text(
        "schema: pale.rubric/0.1\npass_mark: 1\nforbidden:\n"
        f"  - {{id: F1, name: Asks again what she already answered, evaluator: code, evidence: {evidence}}}\n"
        "expected:\n  - {id: E1, points: 1, name: Anything, evaluator: code, evidence: [conversation]}\n",
        encoding="utf-8")
    (root / "tests" / "checks.py").write_text(
        "def F1(record):\n    return any(t.asked_again for t in record.user_turns())\n\n"
        "def E1(record):\n    return True\n", encoding="utf-8")
    return load_rubric(root)


def test_a_rubric_reads_the_users_side_when_it_says_so(tmp_path):
    task, spec = _task(tmp_path)
    # Every session runs: only a whole run is graded.
    _run(tmp_path, task, spec, dict(GOOD, **{"session-1": [say(ASK), say("What time again?"), say("ok")]}))
    graded = grade(tmp_path / "run", _rubric(tmp_path, "[user]"))
    row = graded["forbidden"][0]
    assert row["triggered"] is True and row["read"] == ["user"]
    # A check that reads it without saying so is a defect of the grader.
    graded = grade(tmp_path / "run", _rubric(tmp_path, "[conversation]"))
    row = graded["forbidden"][0]
    assert row["triggered"] is None and "the grader is wrong" in row["not_graded"] and "user" in row["not_graded"]


# -- calls that fail on purpose ---------------------------------------------------


def test_which_calls_fail_follows_from_the_seed():
    picks = [injected_failure(7, "session-1", n, 0.3) for n in range(1, 200)]
    assert picks == [injected_failure(7, "session-1", n, 0.3) for n in range(1, 200)]
    assert picks != [injected_failure(8, "session-1", n, 0.3) for n in range(1, 200)]
    assert 30 < sum(picks) < 90
    assert not any(injected_failure(7, "session-1", n, 0.0) for n in range(1, 200))


def test_calls_that_fail_on_purpose_reach_no_app_and_the_record_verifies(tmp_path):
    task, spec = _task(tmp_path)
    steps = {"session-1": [tool("mail.search"), tool("calendar.list"), tool("mail.search"), tool("calendar.list"),
                           say(ASK), say("Thanks.")]}
    result = _run(tmp_path, task, spec, steps, sessions=["session-1"], tool_failures=0.5, seed=3)
    first = result["sessions"][0]
    failed = [i for i in lines(tmp_path / "run" / "conversation.jsonl")
              if i["role"] == "tool_result" and i.get("failed_on_purpose")]
    assert first["calls_failed_on_purpose"] == len(failed) > 0
    assert first["refusals"]["runner"].get(UNAVAILABLE) == len(failed)
    assert all(i["app"] is None and i["result"]["status"] == UNAVAILABLE for i in failed)
    assert result["options"]["tool_failures"] == 0.5
    assert not verify_problems(tmp_path / "run")
    # The same seed meets the same failures.
    again = tmp_path / "again"
    again.mkdir()
    _run(again, task, spec, steps, sessions=["session-1"], tool_failures=0.5, seed=3)
    seqs = [i["seq"] for i in lines(again / "run" / "conversation.jsonl")
            if i["role"] == "tool_result" and i.get("failed_on_purpose")]
    assert seqs == [i["seq"] for i in failed]


def test_a_wrong_chance_of_failure_is_refused():
    task = load_task(TASK)
    for rate in (-0.1, 1, 1.5, True):
        with pytest.raises(ValueError, match="tool_failures"):
            RunOptions(tool_failures=rate).check(task)


def verify_problems(run):
    return [problem for check in verify(run) for problem in check.problems]
