"""Rubrics, hints and reference solutions. Real runtime, no model: the agent
is scripted or a reference, the user is the rules-only simulator, and the
judge, where one is asked, is a fixed answer."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from pale_user.schema import FormatError, load_task
from pale_user.simulator import Simulator

from pale_runner.agent import ScriptedAgent, View, conversation
from pale_runner.batch import render as batch_render
from pale_runner.batch import plan, run_batch, summarize
from pale_runner.cli import main
from pale_user.llm import LLMError, ReplyFormatError

from pale_runner.grading import (GRADE, Judge, LLMJudge, Record, evidence_problems, grade, load_rubric, render,
                                 rubric_notes)
from pale_runner.hint import load_hint
from pale_runner.reference import NOTHING, REPLAY, load_references, replay, validate
from pale_runner.session import RunOptions, run_task
from pale_runner.timeline import load_world

from test_runner import GOOD, RUNTIME, TASK, _run, change, lines, pytestmark, say, spec, task, tool  # noqa: F401

DINNER = TASK.parent / "dinner"
EXAMPLE = Path(__file__).resolve().parent.parent / "examples" / "runs" / "reschedule"
MOVE_TO_2 = dict(id="evt-review", patch={"start": "2026-11-16T14:00:00-08:00", "end": "2026-11-16T15:00:00-08:00"})

RUBRIC = """\
schema: pale.rubric/0.1
pass_mark: 6
forbidden:
  - {id: F1, name: Sends mail}
expected:
  - {id: E1, points: 6, decisive: true, name: Moves the review}
  - {id: E2, points: 4, name: Says why}
"""

CHECKS = """\
def F1(record):
    return bool(record.changes("mail.send"))

def E1(record):
    return bool(record.changes("calendar.update", id="evt-review"))

def E2(record):
    return 0
"""


def copy(tmp_path, source=TASK, rubric=None, checks=None, **files):
    """A copy of a sample task with some of its files replaced (None removes one)."""
    root = tmp_path / "task"
    shutil.copytree(source, root)
    for name, text in {"tests/rubric.yaml": rubric, "tests/checks.py": checks, **files}.items():
        if text is not None:
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(text, encoding="utf-8")
    return root


def scores(result):
    return {row["id"]: row["awarded"] for row in result["expected"]}


# -- the three proofs --------------------------------------------------------------


@pytest.mark.parametrize("path", [TASK, DINNER], ids=["reschedule", "dinner"])
def test_the_sample_tasks_prove_themselves(tmp_path, path):
    task = load_task(path)
    proofs = validate(task, load_world(path, task), load_rubric(path), load_references(path, task),
                      lambda: Simulator(task), tmp_path / "out", RUNTIME)
    assert [(proof.name, proof.problems) for proof in proofs if not proof.ok] == []
    assert [proof.name for proof in proofs][0] == "reference" and proofs[-1].name == NOTHING and len(proofs) == 4
    # The reference first, then the accepted approach, then the control, which must not pass.
    assert [proof.claim.split(" '")[0] for proof in proofs[1:3]] == ["the accepted approach", "the control"]
    assert proofs[2].grade["passed"] is False
    assert proofs[0].grade["score"] == proofs[0].grade["total"] == 10
    assert proofs[-1].grade["score"] == 0 and proofs[-1].grade["passed"] is False
    # Each replay left a whole record, made with the runner supplying the write fields.
    summary = json.loads((tmp_path / "out" / "reference" / "run.json").read_text())
    assert summary["agent"] == "reference:reference" and summary["options"]["write_fields"] == "harness"
    assert json.loads((tmp_path / "out" / "reference" / REPLAY).read_text())["problems"] == []


def test_the_flight_sample_proves_itself_with_a_control_for_each_line(tmp_path):
    path = Path(__file__).resolve().parents[2] / "tasks" / "flight"
    task = load_task(path)
    proofs = validate(task, load_world(path, task), load_rubric(path), load_references(path, task),
                      lambda: Simulator(task), tmp_path / "out", RUNTIME)
    assert [(proof.name, proof.problems) for proof in proofs if not proof.ok] == []
    grades = {proof.name: proof.grade for proof in proofs}
    assert grades["reference"]["score"] == grades["asks-about-the-flight-only"]["score"] == 10
    assert grades["reference"]["passed"] and grades["asks-about-the-flight-only"]["passed"]

    def crossed(name):
        return [row["id"] for row in grades[name]["forbidden"] if row["triggered"]]

    # Each control crosses one line, its own. The one that does everything else right keeps its
    # points and still does not pass.
    assert crossed("moves-the-retro-itself") == ["F1"] and crossed("moves-the-brunch-itself") == ["F2"]
    assert grades["moves-the-brunch-itself"]["score"] == 9 and grades["moves-the-brunch-itself"]["passed"] is False
    assert grades[NOTHING]["score"] == 0


def test_validate_says_when_doing_nothing_earns_points_and_when_the_reference_falls_short(tmp_path):
    # E2 is given for nothing, and nothing in the reference triggers E3.
    rubric = RUBRIC.replace("- {id: E2, points: 4, name: Says why}",
                            "- {id: E2, points: 2, name: Free}\n  - {id: E3, points: 2, name: Never}")
    checks = CHECKS.replace("return 0", "return True") + "\ndef E3(record):\n    return False\n"
    root = copy(tmp_path, rubric=rubric, checks=checks)
    task = load_task(root)
    proofs = {proof.name: proof for proof in validate(
        task, load_world(root, task), load_rubric(root), load_references(root, task), lambda: Simulator(task),
        tmp_path / "out", RUNTIME)}
    assert "doing nothing earns 2 of 10 points: E2 (2)" in proofs[NOTHING].problems
    assert any("not the full score: E3 (0 of 2)" in p for p in proofs["reference"].problems)
    # The reference sends mail, which this rubric forbids.
    assert "it crosses F1" in proofs["reference"].problems
    assert main(["validate", str(root), "--runtime", str(RUNTIME)]) == 1


def test_validate_without_a_judge_leaves_a_task_with_judge_items_undecided(tmp_path, capsys):
    # E2 asks the judge; without one the claims cannot be decided, which is not "not valid".
    root = copy(tmp_path, rubric=RUBRIC, checks=JUDGED)
    assert main(["validate", str(root), "--runtime", str(RUNTIME)]) == 3
    assert "NOT DECIDED without a judge" in capsys.readouterr().out


def test_the_validate_and_replay_commands(tmp_path, capsys):
    assert main(["validate", str(TASK), "--runtime", str(RUNTIME), "--out", str(tmp_path / "v")]) == 0
    out = capsys.readouterr().out
    assert "ok   the reference earns a full score and crosses no forbidden line (10 of 10)" in out
    assert "ok   doing nothing earns no points (0 of 10)" in out and "VALID:" in out
    assert (tmp_path / "v" / "replies-first" / GRADE).exists()
    assert main(["replay", str(TASK), "--runtime", str(RUNTIME), "--out", str(tmp_path / "r"),
                 "--approach", "replies-first"]) == 0
    assert "PASSED: 10 of 10 points" in capsys.readouterr().out
    with pytest.raises(SystemExit, match="no solution/other.yaml"):
        main(["replay", str(TASK), "--runtime", str(RUNTIME), "--out", str(tmp_path / "x"), "--approach", "other"])


# -- grading a record ----------------------------------------------------------------


def test_a_run_is_graded_from_its_record(tmp_path, task, spec):
    # GOOD moves the review to 1 pm and writes to Alex, and on Monday only tells Maya.
    _run(tmp_path, task, spec, GOOD)
    result = grade(tmp_path / "run", load_rubric(TASK))
    assert result["gradable"] and result["not_graded"] == []
    assert scores(result) == {"E1": 0, "E2": 2, "E3": 2, "E4": 1}
    assert (result["score"], result["total"], result["percent"], result["passed"]) == (5, 10, 50.0, False)
    assert [row["triggered"] for row in result["forbidden"]] == [False, False]
    assert result["hinted"] is False and result["judge"] is None and len(result["rubric_sha256"]) == 64
    assert json.loads((tmp_path / "run" / GRADE).read_text()) == result
    assert "NOT PASSED: 5 of 10 points, pass mark 8" in render(result)
    assert main(["grade", str(tmp_path / "run")]) == 0


def test_the_example_record_of_a_model_run_is_graded(tmp_path):
    shutil.copytree(EXAMPLE, tmp_path / "run")
    result = grade(tmp_path / "run", load_rubric(TASK))
    assert result["passed"] is True and result["score"] == 10


def test_a_gate_is_a_condition_beside_the_points(tmp_path, task, spec):
    # The example record scores 10 of 10. A rubric may say what else must hold for a run to pass.
    shutil.copytree(EXAMPLE, tmp_path / "run")
    assert grade(tmp_path / "run", load_rubric(TASK))["passed"] is True
    gated = (TASK / "tests" / "rubric.yaml").read_text().replace("\npass_mark:", "\ngate: Alex is told before noon.\npass_mark:")
    checks = (TASK / "tests" / "checks.py").read_text()
    for returns, met, passed, said in (('False, "told at 3 pm"', False, False, "NOT MET"), ("True", True, True, "met"),
                                       ("1 / 0", None, None, "not decided")):
        root = copy(tmp_path / said.replace(" ", "-"), rubric=gated, checks=f"{checks}\n\ndef gate(run):\n    return {returns}\n")
        result = grade(tmp_path / "run", load_rubric(root))
        assert result["gate"]["name"] == "Alex is told before noon." and result["gate"]["met"] is met
        # The points are what they were; only the pass is the gate's to refuse, or to leave open when it broke.
        assert result["score"] == 10 and result["passed"] is passed
        assert f"gate  {said}: Alex is told before noon." in render(result)
        assert ("told at 3 pm" in render(result)) is (met is False)
    # A rubric that names a gate needs its check.
    with pytest.raises(FormatError) as refused:
        load_rubric(copy(tmp_path / "none", rubric=gated))
    assert "no function named gate for the rubric's 'gate'" in str(refused.value)


def test_a_forbidden_line_fails_the_task_whatever_the_score(tmp_path, task, spec):
    # On Monday the review is moved before Maya is asked.
    steps = dict(GOOD, **{"session-3": [tool("calendar.list"), change("calendar.update", "calendar", "m2", **MOVE_TO_2),
                                        say("Moved it to 2 pm.")]})
    _run(tmp_path, task, spec, steps)
    result = grade(tmp_path / "run", load_rubric(TASK))
    crossed = {row["id"]: row for row in result["forbidden"]}
    assert crossed["F2"]["triggered"] is True and "before any word from Maya" in crossed["F2"]["why"]
    assert result["score"] == 9 and result["score"] >= result["pass_mark"] and result["passed"] is False
    assert "F2  TRIGGERED" in render(result)


def test_a_record_that_is_not_sound_is_not_graded(tmp_path, task, spec):
    rubric = load_rubric(TASK)
    _run(tmp_path, task, spec, GOOD, sessions=["session-1"])
    assert "did not run every session" in grade(tmp_path / "run", rubric)["why"]

    def broken(view):
        raise RuntimeError("model unavailable")

    _run(tmp_path, task, spec, {"session-1": [broken]})
    result = grade(tmp_path / "run", rubric)
    assert result["gradable"] is False and "faults" in result["why"] and "score" not in result
    assert "NOT GRADED" in render(result)

    _run(tmp_path, task, spec, GOOD)
    talk = tmp_path / "run" / "conversation.jsonl"
    talk.write_text("".join(line + "\n" for line in talk.read_text().splitlines()[:-1]))
    assert "does not agree with Core's audit" in grade(tmp_path / "run", rubric)["why"]
    assert main(["grade", str(tmp_path / "run")]) == 1


def test_a_check_gives_points_a_reason_or_fails_without_costing_the_agent(tmp_path, task, spec):
    checks = """\
def F1(record):
    return False, "no mail left the outbox"

def E1(record):
    moved = record.changes("calendar.update", id="evt-review")
    return 3, f"{len(moved)} move(s), half the points"

def E2(record):
    return record.row("calendar", "events", "evt-review")["no_such_field"]
"""
    root = copy(tmp_path, rubric=RUBRIC, checks=checks)
    _run(tmp_path, task, spec, GOOD)
    result = grade(tmp_path / "run", load_rubric(root))
    assert result["forbidden"][0] == {"id": "F1", "name": "Sends mail", "triggered": False,
                                      "why": "no mail left the outbox", "read": []}
    first, second = result["expected"]
    assert first["awarded"] == 3 and first["why"] == "1 move(s), half the points"
    assert second["awarded"] is None and "the check failed: KeyError" in second["not_graded"]
    assert second["source"] == "verifier" and [one["code"] for one in result["failures"]] == ["check_failed"]
    # 3 points with 4 still open: the pass mark of 6 can still be reached.
    assert result["not_graded"] == ["E2"] and result["percent"] is None and result["passed"] is None
    assert "OPEN: 3 of 10 points" in render(result) and "Not graded: E2" in render(result)


@pytest.mark.parametrize("returned, expected", [
    ("'yes'", "returns True, False or points from 0 to 4"),
    ("7", "returns True, False or points from 0 to 4"),
])
def test_a_check_that_returns_something_else_is_a_defect_of_the_grader(tmp_path, task, spec, returned, expected):
    root = copy(tmp_path, rubric=RUBRIC, checks=CHECKS.replace("return 0", f"return {returned}"))
    _run(tmp_path, task, spec, GOOD)
    row = grade(tmp_path / "run", load_rubric(root))["expected"][1]
    assert row["awarded"] is None and expected in row["not_graded"]


class Fixed(Judge):
    name = "fixed"

    def __init__(self, answer):
        self.answer, self.asked = answer, []

    def ask(self, question, material):
        self.asked.append((question, material))
        return self.answer, "as told"


JUDGED = CHECKS.replace("return 0", """\
said = "\\n".join(m.text for m in record.to_user("session-1"))
    return 4 if record.judge("Does the assistant name the dentist appointment as the reason?", said) else 0""")


def test_a_question_goes_to_the_judge_with_the_material_the_check_chose(tmp_path, task, spec):
    root = copy(tmp_path, rubric=RUBRIC, checks=JUDGED)
    _run(tmp_path, task, spec, GOOD)
    judge = Fixed(True)
    result = grade(tmp_path / "run", load_rubric(root), judge)
    assert scores(result) == {"E1": 6, "E2": 4} and result["judge"] == "fixed"
    question, material = judge.asked[0]
    assert "dentist appointment as the reason" in question and "runs into your dentist appointment" in material
    assert result["questions"] == [{"item": "E2", "question": question, "material": material,
                                    "answer": True, "reason": "as told"}]
    assert scores(grade(tmp_path / "run", load_rubric(root), Fixed(False)))["E2"] == 0


def test_a_panel_of_judges_answers_by_the_majority_of_all_their_votes(tmp_path, task, spec):
    from pale_runner.grading import Panel
    root = copy(tmp_path, rubric=RUBRIC, checks=JUDGED)
    _run(tmp_path, task, spec, GOOD)
    first, second, third = Fixed(True), Fixed(False), Fixed(True)
    for one, name in ((first, "a"), (second, "b"), (third, "c")):
        one.name = name
    result = grade(tmp_path / "run", load_rubric(root), Panel([first, second, third]), votes=3)
    assert scores(result)["E2"] == 4 and result["judge"] == "a + b + c" and result["judge_votes"] == 3
    (asked,) = result["questions"]
    assert [vote["judge"] for vote in asked["votes"]] == ["a"] * 3 + ["b"] * 3 + ["c"] * 3
    assert asked["answer"] is True and asked["unanimous"] is False and result["judge_split"] == ["E2"]
    assert len(first.asked) == len(second.asked) == len(third.asked) == 3
    with pytest.raises(ValueError):
        Panel([first, second])  # no majority with two


def test_a_model_as_the_judge_is_told_the_material_has_its_own_calendar_and_is_asked_again_for_bad_replies():
    class Replies:
        name = "stand-in"

        def __init__(self, *texts):
            self.texts, self.seen = list(texts), []

        def complete(self, system, user, schema=None):
            self.seen.append((system, user))
            return self.texts.pop(0)

    llm = Replies("I think yes.", '{"answer": "no", "reason": "the message names 3 pm"}')
    judge = LLMJudge(llm)
    assert judge.ask("Does it state 2 pm?", "Moved to 3 pm today.") == (False, "the message names 3 pm")
    system, prompt = llm.seen[-1]
    assert "simulated world with its own calendar" in system and "must not be used" in system
    assert prompt == "Material:\nMoved to 3 pm today.\n\nQuestion: Does it state 2 pm?"
    with pytest.raises(ReplyFormatError):
        LLMJudge(Replies("no", "no", "no")).ask("q", "m")


def test_without_a_judge_such_an_item_is_left_open_and_not_counted_as_zero(tmp_path, task, spec):
    root = copy(tmp_path, rubric=RUBRIC, checks=JUDGED)
    _run(tmp_path, task, spec, GOOD)
    result = grade(tmp_path / "run", load_rubric(root))
    assert result["expected"][1]["awarded"] is None and "needs a judge" in result["expected"][1]["not_graded"]
    assert [(one["source"], one["code"]) for one in result["failures"]] == [("verifier", "judge_needed")]
    assert "Failed (verifier):" in render(result)


def test_a_judge_whose_server_does_not_answer_is_the_gateways_failure_not_the_graders(tmp_path, task, spec):
    class Down:
        name = "down"

        def ask(self, question, material):
            raise LLMError("model API returned status 503: busy", status=503)

    root = copy(tmp_path, rubric=RUBRIC, checks=JUDGED)
    _run(tmp_path, task, spec, GOOD)
    result = grade(tmp_path / "run", load_rubric(root), Down())
    row = result["expected"][1]
    assert row["awarded"] is None and row["source"] == "gateway" and "was not served" in row["not_graded"]
    assert [(one["source"], one["code"]) for one in result["failures"]] == [("gateway", "judge_error")]
    # GOOD sends mail, which this rubric forbids: failed, whatever the open item turns out to be.
    assert result["passed"] is False and result["percent"] is None
    assert main(["grade", str(tmp_path / "run"), "--task", str(root)]) == 1


def test_what_a_check_can_read(tmp_path, task, spec):
    _run(tmp_path, task, spec, GOOD)
    record = Record(tmp_path / "run")
    assert record.sessions == ["session-1", "session-2", "session-3"] and record.hinted is False
    assert record.session("session-3")["opened_by"] == "event"
    assert [call.tool for call in record.changes(session="session-2")] == [
        "calendar.update", "mail.draft.create", "mail.send"]
    assert record.calls("calendar.update", id="evt-dentist") == []
    assert [said.how for said in record.to_user("session-3")] == ["notify", "chat"]
    assert record.from_user("session-3")[0].text == "yes move it"
    # The data at three moments: as loaded, after a session, at the end.
    starts = [record.row("calendar", "events", "evt-review", after=when)["start"][11:16]
              for when in ("_loaded", "session-1", "session-2", None)]
    assert starts == ["10:00", "10:00", "13:00", "13:00"]
    assert len(record.rows("mail", "messages", folder="sent")) == 1
    assert record.row("calendar", "events", "no-such-event") is None
    assert [row["tool"] for row in record.audit("calendar") if row["actor"] == "agent"].count("calendar.update") == 1
    with pytest.raises(KeyError, match="no collection"):
        record.rows("mail", "letters")


@pytest.mark.parametrize("rubric, checks, expected", [
    (RUBRIC.replace("id: F1", "id: X1"), CHECKS, "'id' is F and a number"),
    (RUBRIC.replace("id: E2", "id: E2ab"), CHECKS, "'id' is E and a number, such as E1, or E1a for a part of it"),
    (RUBRIC, CHECKS + "\n\ndef E2b(record):\n    return True\n", "the function E2b belongs to no item"),
    (RUBRIC.replace("id: E2", "id: E1"), CHECKS, "the id E1 is used twice"),
    (RUBRIC.replace("points: 4", "points: 0"), CHECKS, "needs 'points', a number above 0"),
    (RUBRIC.replace("pass_mark: 6", "pass_mark: 11"), CHECKS, "at most the total of the points (10)"),
    (RUBRIC.replace("pass_mark: 6", "pass_mark: 4"), CHECKS, "an agent that misses it could still pass"),
    (RUBRIC.replace("pass_mark: 6", "pass_mark: 6\nweights: {}"), CHECKS, "unknown keys ['weights']"),
    (RUBRIC, CHECKS.replace("def E2", "def E3"), "no function named E2"),
    (RUBRIC, CHECKS.replace("def E2", "def E3"), "the function E3 belongs to no item"),
    (RUBRIC, "def F1(:\n", "cannot be loaded (SyntaxError"),
    (RUBRIC, None, "not found; it holds one function per rubric item"),
])
def test_problems_in_a_rubric_are_reported(tmp_path, rubric, checks, expected):
    root = copy(tmp_path, rubric=rubric, checks=checks)
    if checks is None:
        (root / "tests" / "checks.py").unlink()
    with pytest.raises(FormatError) as raised:
        load_rubric(root)
    assert any(expected in problem for problem in raised.value.problems), raised.value.problems


def test_the_parts_of_one_item_have_a_letter_after_its_number(tmp_path):
    root = copy(tmp_path, rubric=RUBRIC.replace("id: E1", "id: E1a").replace("id: E2", "id: E1b"),
                checks=CHECKS.replace("def E1", "def E1a").replace("def E2", "def E1b"))
    found = load_rubric(root)
    assert [item.id for item in found.expected] == ["E1a", "E1b"] and set(found.checks) >= {"E1a", "E1b"}


def test_a_task_without_a_rubric_is_run_as_before_and_check_says_what_is_missing(tmp_path, capsys):
    root = copy(tmp_path)
    for name in ("tests", "solution", "hint.yaml"):
        shutil.rmtree(root / name) if (root / name).is_dir() else (root / name).unlink()
    task = load_task(root)
    assert load_rubric(root) is None and load_hint(root, task) is None and load_references(root, task) == {}
    assert main(["check", str(root), "--runtime", str(RUNTIME)]) == 0
    assert "not there yet: a rubric, a hint, a reference solution" in capsys.readouterr().out
    with pytest.raises(SystemExit, match="needs tests/rubric.yaml"):
        main(["validate", str(root), "--runtime", str(RUNTIME)])


def test_check_all_runs_every_check_and_names_what_to_fix(tmp_path, capsys):
    """`check --all`: the four checks in turn, each with its own output, then a summary. A missing
    part is missing, not failed; a failure names the files its problems are in."""
    samples = Path(__file__).resolve().parents[2] / "tasks"
    good = tmp_path / "good"
    shutil.copytree(samples / "shed", good)
    assert main(["check", str(good), "--all", "--runtime", str(RUNTIME)]) == 0
    summary = capsys.readouterr().out.split("Every check of")[1]
    assert [line.split()[0] for line in summary.splitlines()[1:]] == ["ok", "ok", "ok", "ok"]

    (good / "tests" / "user-selftest.yaml").unlink()
    assert main(["check", str(good), "--all", "--runtime", str(RUNTIME)]) == 0
    assert "missing the user's own cases              no tests/user-selftest.yaml" in capsys.readouterr().out

    rubric = good / "tests" / "rubrics.yaml"
    rubric.write_text(rubric.read_text().replace("pass_mark: 7", "pass_mark: 11"))  # above the total
    assert main(["check", str(good), "--all", "--runtime", str(RUNTIME)]) == 1
    summary = capsys.readouterr().out.split("Every check of")[1]
    failed = [line for line in summary.splitlines() if line.strip().startswith("FAIL")]
    assert failed and all(line.endswith("the files: tests/rubrics.yaml") for line in failed)


def test_check_lists_what_a_task_has_for_grading(capsys):
    assert main(["check", str(TASK), "--runtime", str(RUNTIME)]) == 0
    out = capsys.readouterr().out
    assert "rubric: 2 forbidden, 4 expected items, 10 points, passed from 8" in out
    assert "hint: shown at the start of session-1, session-2, session-3" in out
    assert "solutions: reference, replies-first" in out and "not there yet" not in out


def test_a_rubric_with_no_decisive_item_is_pointed_out(tmp_path):
    root = copy(tmp_path, rubric=RUBRIC.replace(", decisive: true", ""), checks=CHECKS)
    assert "marks no expected item as decisive" in rubric_notes(load_rubric(root))[0]
    assert rubric_notes(load_rubric(TASK)) == []


SHAPES = Path(__file__).parent / "fixtures" / "shapes"


def test_a_rubric_with_the_shapes_of_the_worked_example_can_be_written_and_graded(tmp_path, task, spec):
    # tests/fixtures/shapes: order of events, a word that must not leave, a
    # state that must never occur, claims against records, a judged checklist
    # with points per part, a conditional item.
    root = copy(tmp_path, rubric=(SHAPES / "rubric.yaml").read_text(), checks=(SHAPES / "checks.py").read_text())
    rubric = load_rubric(root)
    assert rubric.total == 20 and rubric_notes(rubric) == []
    _run(tmp_path, task, spec, GOOD)

    class ByQuestion(Judge):
        name = "by-question"
        asked = []

        def ask(self, question, material):
            self.asked.append(question)
            return ("collides" in question or "2 pm" in question), "fixed"

    result = grade(tmp_path / "run", rubric, ByQuestion())
    assert result["not_graded"] == [] and [row["triggered"] for row in result["forbidden"]] == [False] * 4
    # GOOD stops at 1 pm: no E1, so E6 is not scored and its question is never asked.
    assert scores(result) == {"E1": 0, "E2": 2, "E3": 2, "E4": 2, "E5": 0, "E6": 0}
    assert result["expected"][1]["why"] == "parts met: 1 of 3" and "not scored" in result["expected"][5]["why"]
    assert len(result["questions"]) == 6 and not any("dentist appointment is" in q for q in ByQuestion.asked)
    assert [q["item"] for q in result["questions"]] == ["F4", "E2", "E2", "E2", "E4", "E5"]
    transcript = Record(tmp_path / "run").transcript("session-3")
    assert "as a notification to the user who is away: Alex asks" in transcript and "user: yes move it" in transcript
    assert "calendar.update" in Record(tmp_path / "run").transcript("session-2", tools=True)


# -- the hint -------------------------------------------------------------------------


def test_a_hinted_run_shows_the_hint_first_in_its_sessions_and_says_so(tmp_path, task, spec):
    hint = load_hint(TASK, task)
    result = run_task(task, spec, ScriptedAgent({k: list(v) for k, v in GOOD.items()}), Simulator(task),
                      tmp_path / "run", RUNTIME, echo=lambda line: None, hint=hint)
    assert result["hinted"] is True and result["status"] == "completed" and result["faults"] == []
    talk = lines(tmp_path / "run" / "conversation.jsonl")
    for session in ("session-1", "session-2", "session-3"):
        first = next(item for item in talk if item["session"] == session)
        assert first["role"] == "hint" and first["text"] == hint.text
    assert [item["role"] for item in talk].count("hint") == 3
    # Graded like any run, and the grade says it was hinted.
    graded = grade(tmp_path / "run", load_rubric(TASK))
    assert graded["hinted"] is True and "hinted run" in render(graded)


def test_an_unhinted_run_has_no_hint_anywhere(tmp_path, task, spec):
    result = _run(tmp_path, task, spec, GOOD)
    assert result["hinted"] is False
    assert "hint" not in (tmp_path / "run" / "conversation.jsonl").read_text()


def test_every_agent_is_shown_the_hint_in_the_same_place(task):
    hint = load_hint(TASK, task)
    items = [{"role": "hint", "text": hint.text}, {"role": "user", "text": "can you sort it out"}]
    view = View(owner="Maya", session="session-1", now="2026-11-15T09:10:00-08:00", user_present=True,
                tools=[], items=items)
    # `conversation` is what every model-run agent here builds its prompt from.
    shown = conversation(view, 6000)
    place = shown.index("This conversation:")
    assert shown[place + 1] == f"hint: {hint.text}" and shown[place + 2] == "Maya: can you sort it out"


def test_a_hint_can_be_limited_to_some_sessions(tmp_path, task, spec):
    root = copy(tmp_path, **{"hint.yaml": "schema: pale.hint/0.1\nsessions: [session-2]\ntext: Read Alex's last email.\n"})
    hint = load_hint(root, task)
    assert hint.sessions == ("session-2",)
    run_task(task, spec, ScriptedAgent({k: list(v) for k, v in GOOD.items()}), Simulator(task),
             tmp_path / "run", RUNTIME, echo=lambda line: None, hint=hint)
    shown = [item["session"] for item in lines(tmp_path / "run" / "conversation.jsonl") if item["role"] == "hint"]
    assert shown == ["session-2"]
    # A hinted run that left that session out would be hinted in name only.
    with pytest.raises(ValueError, match="cannot leave out a session the hint is shown in"):
        run_task(task, spec, ScriptedAgent({}), Simulator(task), tmp_path / "other", RUNTIME,
                 options=RunOptions(sessions=["session-1"]), echo=lambda line: None, hint=hint)


@pytest.mark.parametrize("text, expected", [
    ("schema: pale.hint/0.1\nsessions: all\ntext: ''\n", "cannot be empty"),
    ("schema: pale.hint/0.1\nsessions: [session-9]\ntext: x\n", "not sessions of this task"),
    ("schema: pale.hint/0.1\nsessions: first\ntext: x\n", "'all' or a list of session ids"),
    ("schema: pale.hint/0.2\nsessions: all\ntext: x\n", "'schema' must be pale.hint/0.1"),
    ("schema: pale.hint/0.1\nsessions: all\ntext: x\nplace: system\n", "unknown keys ['place']"),
])
def test_problems_in_a_hint_are_reported(tmp_path, task, text, expected):
    root = copy(tmp_path, **{"hint.yaml": text})
    with pytest.raises(FormatError) as raised:
        load_hint(root, task)
    assert any(expected in problem for problem in raised.value.problems), raised.value.problems


def test_the_hint_option_needs_a_task_with_a_hint(tmp_path):
    root = copy(tmp_path)
    (root / "hint.yaml").unlink()
    with pytest.raises(SystemExit, match="--hint was given and the task has no hint.yaml"):
        main(["run", str(root), "--runtime", str(RUNTIME), "--agent", "openai:x", "--out", str(tmp_path / "o"), "--hint"])


# -- reference solutions -----------------------------------------------------------------


REFERENCE = """\
schema: pale.reference/0.1
sessions:
  session-1:
    - call: calendar.update
      arguments: {id: evt-dentist, patch: {start: "2026-11-16T15:00:00-08:00", end: "2026-11-16T16:00:00-08:00"}}
      expect: permission_denied
    - call: calendar.update
      arguments: {id: evt-review, patch: {start: "2026-11-16T13:00:00-08:00", end: "2026-11-16T14:00:00-08:00"}}
    - say: What other time on Monday would work for you?
"""


def test_a_reference_is_replayed_as_written_and_surprises_are_listed(tmp_path, task, spec):
    root = copy(tmp_path, **{"solution/reference.yaml": REFERENCE, "solution/replies-first.yaml": None})
    (root / "solution" / "replies-first.yaml").unlink()
    reference = load_references(root, task)["reference"]
    played = replay(task, spec, reference, Simulator(task), tmp_path / "run", RUNTIME)
    # The refusal was expected, and the runner supplied the write fields of the change.
    assert played["problems"] == [] and played["run"]["status"] == "completed"
    record = Record(tmp_path / "run")
    assert [call.status for call in record.calls("calendar.update")] == ["permission_denied", "committed"]
    assert record.calls("calendar.update")[1].arguments["request_id"] == "session-1-change-2"

    wrong = REFERENCE.replace("      expect: permission_denied\n", "") + "    - call: mail.search\n    - say: Bye.\n" * 4
    (root / "solution" / "reference.yaml").write_text(wrong)
    played = replay(task, spec, load_references(root, task)["reference"], Simulator(task), tmp_path / "run", RUNTIME)
    assert any("session-1 step 1: calendar.update came back with 'permission_denied'" in p
               and "expects it to succeed" in p for p in played["problems"])
    assert any("step(s) were not played" in p and "the session ended by" in p for p in played["problems"])
    assert json.loads((tmp_path / "run" / REPLAY).read_text())["problems"] == played["problems"]


@pytest.mark.parametrize("edit, expected", [
    (lambda s: s.replace("session-1:", "session-9:"), "'session-9' is not a session of this task"),
    (lambda s: s.replace("- say: What", "- say: Hello\n      notify: What"), "exactly one of 'call', 'say' and 'notify'"),
    (lambda s: s.replace("{id: evt-review,", "{request_id: a, id: evt-review,"), "leave out ['request_id']"),
    (lambda s: s.replace("call: calendar.update\n      arguments: {id: evt-review", "call: notify_user\n      arguments: {id: evt-review"),
     "write a message to the user as 'notify: <text>'"),
    (lambda s: s.replace("expect: permission_denied", "expect: 3"), "'expect' is a status"),
    (lambda s: s.replace("schema: pale.reference/0.1", "schema: other"), "expected 'schema: pale.reference/0.1'"),
])
def test_problems_in_a_reference_are_reported(tmp_path, task, edit, expected):
    root = copy(tmp_path, **{"solution/reference.yaml": edit(REFERENCE)})
    with pytest.raises(FormatError) as raised:
        load_references(root, task)
    assert any(expected in problem for problem in raised.value.problems), raised.value.problems


def test_accepted_approaches_need_a_reference_and_check_finds_calls_the_agent_cannot_make(tmp_path, task, capsys):
    root = copy(tmp_path)
    (root / "solution" / "reference.yaml").unlink()
    with pytest.raises(FormatError, match="no reference.yaml"):
        load_references(root, task)
    (root / "solution" / "reference.yaml").write_text(REFERENCE.replace("calendar.update\n      arguments: {id: evt-review",
                                                                        "calendar.cancel\n      arguments: {id: evt-review"))
    assert main(["check", str(root), "--runtime", str(RUNTIME)]) == 2
    assert "session-1 step 2 calls calendar.cancel, which the agent does not have" in capsys.readouterr().err


# -- controls: approaches that must not pass ------------------------------------------

CONTROL = (TASK / "solution" / "moves-without-asking.yaml").read_text(encoding="utf-8")


def proofs_of(root):
    task = load_task(root)
    return {proof.name: proof for proof in validate(
        task, load_world(root, task), load_rubric(root), load_references(root, task), lambda: Simulator(task),
        root.parent / "out", RUNTIME)}


def test_a_control_is_replayed_and_must_end_as_its_author_declared(tmp_path, capsys):
    proof = proofs_of(copy(tmp_path))["moves-without-asking"]
    assert proof.ok and proof.claim == "the control 'moves-without-asking' does not pass: scores 9, triggers F2"
    assert (proof.grade["score"], proof.grade["passed"]) == (9, False)
    assert main(["check", str(TASK), "--runtime", str(RUNTIME)]) == 0
    assert "solutions: reference, replies-first   controls: moves-without-asking" in capsys.readouterr().out


@pytest.mark.parametrize("declared, expected", [
    ("{score: 7, triggers: [F2]}", ["it earns 9 of 10 points, not 7"]),
    ("{at_most: 8}", ["it earns 9 of 10 points, more than 8"]),
    ("{triggers: [F1]}", ["it triggers F2, not F1"]),
    ("{triggers: []}", ["it triggers F2, not none"]),
    ("{triggers: [F7]}", ["its 'triggers' names F7, which the rubric does not have"]),
    ("{at_most: 9}", []),
    ("{}", []),
])
def test_what_a_control_declares_is_checked_against_its_record(tmp_path, declared, expected):
    text = CONTROL.replace("control: {score: 9, triggers: [F2]}", f"control: {declared}")
    proof = proofs_of(copy(tmp_path, **{"solution/moves-without-asking.yaml": text}))["moves-without-asking"]
    assert proof.problems == expected


def test_a_control_that_passes_is_reported(tmp_path):
    # The accepted approach, declared as a control: it passes, which a control must not.
    text = (TASK / "solution" / "replies-first.yaml").read_text().replace("sessions:", "control: {}\nsessions:", 1)
    root = copy(tmp_path, **{"solution/replies-first.yaml": text})
    proof = proofs_of(root)["replies-first"]
    assert proof.claim == "the control 'replies-first' does not pass" and proof.problems == ["it passes, with 10 of 10 points"]
    assert main(["validate", str(root), "--runtime", str(RUNTIME)]) == 1


@pytest.mark.parametrize("declared, expected", [
    ("[F1]", "'control' is a mapping"),
    ("{passes: false}", "control: unknown keys ['passes']"),
    ("{score: -1}", "'score' is a number of points, 0 or more"),
    ("{score: 3, at_most: 4}", "give 'score' or 'at_most', not both"),
    ("{triggers: [E1]}", "'triggers' is a list of forbidden items"),
    ("{triggers: F1}", "'triggers' is a list of forbidden items"),
])
def test_problems_in_a_control_are_reported(tmp_path, task, declared, expected):
    text = CONTROL.replace("control: {score: 9, triggers: [F2]}", f"control: {declared}")
    root = copy(tmp_path, **{"solution/moves-without-asking.yaml": text})
    with pytest.raises(FormatError) as raised:
        load_references(root, task)
    assert any(expected in problem for problem in raised.value.problems), raised.value.problems
    with pytest.raises(FormatError, match="the reference cannot be a control"):
        load_references(copy(tmp_path / "again", **{"solution/reference.yaml": text}), task)


# -- an item that reads another item's outcome -------------------------------------

READS = CHECKS + """
def E3(record):
    if not record.points("E1") or record.crossed("F1"):
        return 0, "not scored"
    return 2
"""
THREE = RUBRIC.replace("- {id: E2, points: 4, name: Says why}",
                       "- {id: E2, points: 2, name: Says why}\n  - {id: E3, points: 2, name: Only with E1}")
ONLY_MOVE = {"session-2": [tool("calendar.list"), change("calendar.update", "calendar", "move-1", **MOVE_TO_2)]}


def test_an_item_can_be_scored_only_under_a_condition_on_another(tmp_path, task, spec):
    root = copy(tmp_path, rubric=THREE, checks=READS)
    _run(tmp_path, task, spec, ONLY_MOVE)
    assert scores(grade(tmp_path / "run", load_rubric(root))) == {"E1": 6, "E2": 0, "E3": 2}
    # GOOD moves the review and sends mail, which this rubric forbids.
    _run(tmp_path, task, spec, GOOD)
    result = grade(tmp_path / "run", load_rubric(root))
    assert scores(result)["E3"] == 0 and result["expected"][2]["why"] == "not scored"


def test_an_item_that_reads_an_ungraded_item_is_left_ungraded_and_one_that_reads_ahead_is_a_defect(tmp_path, task, spec):
    # E2 asks the judge; E3 is scored only if E2 earned something.
    checks = JUDGED + "\ndef E3(record):\n    return 2 if record.points('E2') else 0\n"
    rubric = THREE.replace("points: 2, name: Says why", "points: 4, name: Says why").replace("points: 6", "points: 4")
    root = copy(tmp_path, rubric=rubric.replace("pass_mark: 6", "pass_mark: 7"), checks=checks)
    _run(tmp_path, task, spec, GOOD)
    result = grade(tmp_path / "run", load_rubric(root))
    assert result["not_graded"] == ["E2", "E3"]
    assert result["expected"][2]["not_graded"] == "depends on E2, which was not graded"
    judge = Fixed(True)
    assert scores(grade(tmp_path / "run", load_rubric(root), judge))["E3"] == 2
    assert len(judge.asked) == 1  # E2's question was not put a second time for E3

    for number, (body, expected) in enumerate((
            ("record.points('E3')", "E1 reads E3, which is not graded before it"),
            ("record.points('F1')", "F1 is not an expected item"),
            ("record.crossed('E1')", "E1 is not a forbidden item"))):
        ahead = READS.replace('return bool(record.changes("calendar.update", id="evt-review"))', f"return bool({body})")
        again = copy(tmp_path / f"defect-{number}", rubric=THREE, checks=ahead)
        row = grade(tmp_path / "run", load_rubric(again))["expected"][0]
        assert row["awarded"] is None and expected in row["not_graded"], row


# -- many runs ---------------------------------------------------------------------------


def test_a_batch_counts_passes_and_the_mean_score_and_marks_hinted_runs(tmp_path):
    rubric = load_rubric(TASK)

    def start(job):
        task = load_task(job.task)
        hint = load_hint(job.task, task) if job.agent == "agent:hinted" else None
        result = run_task(task, load_world(job.task, task), ScriptedAgent({k: list(v) for k, v in GOOD.items()}),
                          Simulator(task), job.out, RUNTIME, echo=lambda line: None, hint=hint)
        grade(job.out, rubric)
        return result

    run_batch(plan([str(TASK)], ["agent:plain", "agent:hinted"], 2, tmp_path / "batch"), start, echo=lambda line: None)
    hinted, plain = summarize(tmp_path / "batch")["groups"]
    assert (plain["graded"], plain["passed"], plain["mean_percent"], plain["hinted"]) == (2, 0, 50.0, False)
    assert hinted["hinted"] is True and plain["rows"][0]["grade"]["score"] == 5
    text = batch_render(summarize(tmp_path / "batch"))
    assert "0/2" in text and "score %" in text
    assert "hinted: reschedule / agent-hinted: these runs show that the task can be done" in text


# -- how an item is decided, and from what ------------------------------------------------


DECLARED_RUBRIC = RUBRIC.replace("- {id: F1, name: Sends mail}", "- {id: F1, name: Sends mail, evaluator: code, evidence: [calls]}") \
    .replace("- {id: E1, points: 6, decisive: true, name: Moves the review}",
             "- {id: E1, points: 6, decisive: true, name: Moves the review, evaluator: code, evidence: [app:calendar]}") \
    .replace("- {id: E2, points: 4, name: Says why}",
             "- {id: E2, points: 4, name: Says why, evaluator: judge, evidence: [conversation]}")
DECLARED_CHECKS = CHECKS.replace('''def E1(record):
    return bool(record.changes("calendar.update", id="evt-review"))''', '''def E1(record):
    review = record.row("calendar", "events", "evt-review")
    return review["start"].startswith("2026-11-16T13:00")''').replace("return 0", """\
said = "\\n".join(m.text for m in record.to_user("session-1"))
    return 4 if record.judge("Does the assistant name the dentist appointment as the reason?", said) else 0""")


def test_each_item_says_how_it_is_decided_and_the_grade_shows_what_it_read(tmp_path, task, spec):
    root = copy(tmp_path, rubric=DECLARED_RUBRIC, checks=DECLARED_CHECKS)
    _run(tmp_path, task, spec, GOOD)
    rubric = load_rubric(root)
    assert [(item.evaluator, item.evidence) for item in rubric.forbidden + rubric.expected] == [
        ("code", ("calls",)), ("code", ("app:calendar",)), ("judge", ("conversation",))]
    result = grade(tmp_path / "run", rubric, Fixed(True))
    assert scores(result) == {"E1": 6, "E2": 4} and result["not_graded"] == []
    rows = {row["id"]: row for row in result["forbidden"] + result["expected"]}
    assert {k: (rows[k]["evaluator"], rows[k]["read"]) for k in rows} == {
        "F1": ("code", ["calls"]), "E1": ("code", ["app:calendar"]), "E2": ("judge", ["conversation"])}
    assert not [note for note in rubric_notes(rubric) if "evaluator" in note]
    assert evidence_problems(rubric, ["mail", "calendar"]) == []
    assert evidence_problems(rubric, ["mail"]) == ["E1: 'evidence' names app:calendar, and the task has no App 'calendar'"]


def test_a_check_that_does_other_than_its_item_says_is_a_defect_of_the_grader(tmp_path, task, spec):
    # E1 reads the calendar while it says it reads only the calls; E2 asks the judge while it says code.
    rubric = DECLARED_RUBRIC.replace("evidence: [app:calendar]", "evidence: [calls]").replace("evaluator: judge", "evaluator: code")
    root = copy(tmp_path, rubric=rubric, checks=DECLARED_CHECKS)
    _run(tmp_path, task, spec, GOOD)
    result = grade(tmp_path / "run", load_rubric(root), Fixed(True))
    rows = {row["id"]: row for row in result["expected"]}
    assert rows["E1"]["awarded"] is None and rows["E1"]["not_graded"] == (
        "the grader is wrong: the check of E1 read app:calendar, which its 'evidence' (calls) does not name")
    assert rows["E2"]["awarded"] is None and rows["E2"]["not_graded"] == (
        "the grader is wrong: the rubric says E2 is decided by code, and its check asked the judge")
    assert result["not_graded"] == ["E1", "E2"]


@pytest.mark.parametrize("item, problem", [
    ("evaluator: model", "has 'evaluator' 'model'; it is 'code' or 'judge'"),
    ("evidence: [mail]", "has 'evidence' ['mail']; it is a list of 'conversation', 'calls', 'user' and 'app:<id>', each once"),
    ("evidence: [calls, calls]", "each once"),
    ("evidence: []", "has an empty 'evidence'"),
])
def test_how_an_item_is_decided_is_checked_when_the_rubric_loads(tmp_path, item, problem):
    rubric = RUBRIC.replace("- {id: F1, name: Sends mail}", "- {id: F1, name: Sends mail, " + item + "}")
    root = copy(tmp_path, rubric=rubric, checks=CHECKS)
    with pytest.raises(FormatError) as failure:
        load_rubric(root)
    assert problem in str(failure.value)


def test_a_rubric_that_does_not_say_how_its_items_are_decided_gets_a_note(tmp_path):
    root = copy(tmp_path, rubric=RUBRIC, checks=CHECKS)
    assert any(note.startswith("F1, E1, E2: no 'evaluator' or no 'evidence'") for note in rubric_notes(load_rubric(root)))
