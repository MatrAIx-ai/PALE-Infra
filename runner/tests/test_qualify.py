"""A run's budget, a judge asked several times, and the difficulty thresholds.
Real runtime, no model."""

from __future__ import annotations

import json

import pytest

from pale_user.schema import load_task
from pale_user.simulator import Simulator

from pale_runner.agent import WRITE_FIELDS_HARNESS, Agent, ScriptedAgent
from pale_runner.batch import plan, run_batch, summarize
from pale_runner.batch import render as batch_render
from pale_runner.cli import main
from pale_runner.grading import Judge, grade, load_rubric, render
from pale_runner.hint import load_hint
from pale_runner.memory import NONE
from pale_runner.qualify import MET, NOT_MET, OPEN, PROJECT_ROSTER, _is, _model, qualified, qualify
from pale_runner.qualify import render as qualify_render
from pale_runner.reference import NothingAgent, ReferenceAgent, load_references
from pale_runner.session import Budget, RunOptions, run_task
from pale_runner.timeline import load_world
from pale_runner.verify import verify

from test_grading import CHECKS, JUDGED, RUBRIC, copy, scores
from test_runner import GOOD, RUNTIME, TASK, _run, lines, pytestmark, spec, task  # noqa: F401


# -- the budget ------------------------------------------------------------------------


def test_a_run_that_uses_up_its_budget_goes_on_without_the_agent_and_is_graded(tmp_path, task, spec):
    # GOOD makes two calls in its first turn; the limit is reached there.
    result = _run(tmp_path, task, spec, GOOD, budget={"tool_calls": 2})
    assert result["status"] == "completed" and result["faults"] == [] and result["sessions_not_run"] == []
    assert result["options"]["budget"] == {"tool_calls": 2}
    assert result["budget"] == {
        "limits": {"tool_calls": 2}, "spent": {"tool_calls": 2}, "turns_not_measured": {},
        "exhausted": {"limit": "tool_calls", "allowed": 2, "spent": 2, "session": "session-1", "agent_turn": 1}}
    first, second, third = result["sessions"]
    # The turn that reached the limit was not cut short: its text went to the user, who answered.
    assert (first["agent_turns"], first["user_messages"], first["ended_by"]) == (1, 2, "budget")
    # The later sessions took place, with their events, and the agent had no turn in them.
    assert [(s["agent_turns"], s["tool_calls"], s["ended_by"]) for s in (second, third)] == [(0, 0, "budget")] * 2
    assert second["events_applied"] and [s["opened_by"] for s in (second, third)] == ["user", "event"]
    assert second["user_messages"] == 1  # the user opened it and nobody answered
    entries = lines(tmp_path / "run" / "conversation.jsonl")
    assert [e["session"] for e in entries if e["role"] == "budget_exhausted"] == ["session-1", "session-2", "session-3"]
    # The record is whole: it agrees with Core's audit and is graded as it stands.
    assert not [problem for check in verify(tmp_path / "run") for problem in check.problems]
    graded = grade(tmp_path / "run", load_rubric(TASK))
    assert graded["gradable"] and graded["score"] == 0 and graded["passed"] is False


def test_a_run_within_its_budget_is_as_a_run_without_one(tmp_path, task, spec):
    result = _run(tmp_path, task, spec, GOOD, budget={"tool_calls": 500})
    assert result["budget"]["exhausted"] is None and result["budget"]["spent"]["tool_calls"] > 2
    assert [s["ended_by"] for s in result["sessions"]].count("budget") == 0
    assert _run(tmp_path / "plain", task, spec, GOOD)["budget"] is None


def test_a_limit_on_what_the_agent_reports_is_kept_as_far_as_it_reports_it(tmp_path, task, spec):
    class Reporting(ScriptedAgent):
        def turn(self, view, call):
            self.usage = {"cost_usd": 0.4, "output_tokens": 100}
            return super().turn(view, call)

    steps = {session: list(found) for session, found in GOOD.items()}
    result = run_task(task, spec, Reporting(steps), Simulator(task), tmp_path / "run", RUNTIME,
                      options=RunOptions(budget={"cost_usd": 1.0}), echo=lambda line: None)
    # 0.4 a turn: the third turn of the run is the one that reaches 1.0.
    assert result["budget"]["exhausted"] == {"limit": "cost_usd", "allowed": 1.0, "spent": 1.2,
                                             "session": "session-1", "agent_turn": 3}
    assert sum(s["agent_turns"] for s in result["sessions"]) == 3
    assert [s["ended_by"] for s in result["sessions"]][1:] == ["budget", "budget"]
    # An agent that reports nothing cannot be held to such a limit, and the run says so.
    silent = _run(tmp_path / "silent", task, spec, GOOD, budget={"cost_usd": 1.0})
    assert silent["budget"]["exhausted"] is None and silent["budget"]["turns_not_measured"]["cost_usd"] >= 3


def test_what_a_budget_counts():
    budget = Budget({"tool_calls": 5, "output_tokens": 100})
    budget.turn("session-1", 1, 3, {"output_tokens": 40})
    budget.turn("session-1", 2, 1, None)
    assert budget.exhausted is None and budget.not_measured == {"output_tokens": 1}
    budget.turn("session-2", 1, 1, {"output_tokens": 70})
    # Both limits are reached in this turn; the first one named is kept as the place.
    assert budget.exhausted["limit"] == "tool_calls" and budget.spent == {"tool_calls": 5, "output_tokens": 110}
    assert Budget({}).summary() is None


@pytest.mark.parametrize("budget", [{"tool_calls": 0}, {"cost_usd": -1}, {"cost_usd": True}])
def test_a_budget_is_above_zero(task, budget):
    with pytest.raises(ValueError, match="must be a number above 0"):
        RunOptions(budget=budget).check(task)


def test_the_budget_option(tmp_path, capsys):
    for wrong in ("tool_calls", "tool_calls=many", "=3"):
        with pytest.raises(SystemExit, match="NAME=NUMBER"):
            main(["run", str(TASK), "--runtime", str(RUNTIME), "--agent", "scripted:x", "--out", str(tmp_path / "x"),
                  "--budget", wrong])


# -- the judge's votes -----------------------------------------------------------------


class Turns(Judge):
    """Answers in the order given, over and over."""

    name = "turns"

    def __init__(self, *answers):
        self.answers, self.asked = answers, 0

    def ask(self, question, material):
        said = self.answers[self.asked % len(self.answers)]
        self.asked += 1
        return said, f"vote {self.asked}"


def test_each_question_is_put_as_often_as_there_are_votes_and_the_majority_decides(tmp_path, task, spec):
    root = copy(tmp_path, rubric=RUBRIC, checks=JUDGED)
    _run(tmp_path, task, spec, GOOD)
    judge = Turns(True, False, True)
    result = grade(tmp_path / "run", load_rubric(root), judge, votes=3)
    assert judge.asked == 3 and scores(result)["E2"] == 4
    assert (result["judge_votes"], result["judge_split"]) == (3, ["E2"])
    asked = result["questions"][0]
    assert asked["answer"] is True and asked["unanimous"] is False
    # The reason kept with the answer is one that was given for it.
    assert asked["reason"] == "vote 1"
    assert asked["votes"] == [{"answer": True, "reason": "vote 1"}, {"answer": False, "reason": "vote 2"},
                              {"answer": True, "reason": "vote 3"}]
    assert "The judge's 3 votes differed on E2" in render(result)
    lost = grade(tmp_path / "run", load_rubric(root), Turns(False, True, False), votes=3)
    assert scores(lost)["E2"] == 0 and lost["questions"][0]["reason"] == "vote 1"


def test_votes_that_agree_leave_nothing_to_point_out(tmp_path, task, spec):
    root = copy(tmp_path, rubric=RUBRIC, checks=JUDGED)
    _run(tmp_path, task, spec, GOOD)
    result = grade(tmp_path / "run", load_rubric(root), Turns(True), votes=5)
    assert result["judge_split"] == [] and result["questions"][0]["unanimous"] is True
    assert len(result["questions"][0]["votes"]) == 5 and "votes differed" not in render(result)
    # One vote is written as before: there is nothing to compare.
    once = grade(tmp_path / "run", load_rubric(root), Turns(True))
    assert once["judge_votes"] == 1 and "votes" not in once["questions"][0]
    assert grade(tmp_path / "run", load_rubric(root))["judge_votes"] is None


@pytest.mark.parametrize("votes", [0, 2, 4, -1])
def test_the_votes_are_an_odd_number(tmp_path, task, spec, votes, capsys):
    root = copy(tmp_path, rubric=RUBRIC, checks=JUDGED)
    _run(tmp_path, task, spec, GOOD)
    with pytest.raises(ValueError, match="odd number"):
        grade(tmp_path / "run", load_rubric(root), Turns(True), votes=votes)
    with pytest.raises(SystemExit, match="odd number"):
        main(["grade", str(tmp_path / "run"), "--task", str(root), "--judge-votes", str(votes)])


# -- the thresholds --------------------------------------------------------------------

WITH = {"agent": "m", "user": "rules", "runtime": "abc", "registry": "r", "options.max_steps": 30}


def row(percent=0.0, passed=False, hinted=False, clean=True, whole=True, graded=True, **more):
    """One run as a batch's summary holds it."""
    found = None
    if graded:
        found = {"score": percent / 10, "total": 10, "percent": percent if whole else None,
                 "passed": passed if whole else None, "not_graded": [] if whole else ["E2"],
                 "rubric_sha256": more.pop("rubric", "one"), "judge": more.pop("judge", None),
                 "judge_votes": more.pop("judge_votes", None), "judge_split": more.pop("judge_split", [])}
    return {"run": more.pop("run", "runs/01"), "clean": clean, "hinted": hinted, "grade": found,
            "why_not_clean": "faults ['session-1:agent_error']", "budget_exhausted": more.pop("exhausted", None),
            "budget_not_measured": {}, "made_with": {**WITH, **more}}


def states(model):
    return [criterion["state"] for criterion in model["criteria"]]


FULL = row(100.0, True, hinted=True)


def test_a_task_that_meets_every_threshold():
    model = _model("t", "m", [row(40.0), row(20.0), FULL])
    assert model["verdict"] == MET and states(model) == [MET] * 5 and model["flagship"] is False
    assert model["unhinted"] == {"counted": 2, "passed": 0, "mean_percent": 30.0, "without_whole_grade": 0}
    # Exactly 30% does not meet the flagship cutoff; below it does.
    assert _model("t", "m", [row(40.0), row(19.0), FULL])["flagship"] is True


def test_the_cutoff_is_strict_and_one_pass_is_enough_to_miss_it():
    half = _model("t", "m", [row(50.0), FULL])
    assert half["verdict"] == NOT_MET and states(half)[2] == NOT_MET and "50%" in half["criteria"][2]["found"]
    assert _model("t", "m", [row(49.99), FULL])["verdict"] == MET
    passed = _model("t", "m", [row(10.0), row(80.0, True), FULL])
    assert passed["verdict"] == NOT_MET and passed["criteria"][1]["found"] == "1/2 passed"
    # Hinted runs are not among the rollouts: a hinted pass does not count against the task.
    assert _model("t", "m", [row(10.0), FULL])["unhinted"]["counted"] == 1


def test_runs_that_are_not_clean_are_left_out_and_listed():
    model = _model("t", "m", [row(10.0), row(90.0, True, clean=False, run="runs/02"), FULL])
    assert model["verdict"] == MET and model["unhinted"]["counted"] == 1
    assert model["left_out"] == [{"run": "runs/02", "why": "faults ['session-1:agent_error']"}]


def test_a_clean_run_without_a_whole_grade_leaves_the_question_open():
    for unfinished in (row(whole=False), row(graded=False)):
        model = _model("t", "m", [row(10.0), unfinished, FULL])
        assert model["verdict"] == OPEN and states(model)[:3] == [OPEN, OPEN, OPEN]
        assert "cannot be left out" in model["criteria"][0]["found"]
    # A pass among the graded runs settles it whatever the others turn out to be.
    assert _model("t", "m", [row(80.0, True), row(whole=False), FULL])["verdict"] == NOT_MET
    assert _model("t", "m", [FULL])["verdict"] == OPEN


def test_the_hinted_run_must_reach_the_full_score_and_pass():
    assert states(_model("t", "m", [row(10.0)]))[3] == OPEN
    short = _model("t", "m", [row(10.0), row(90.0, True, hinted=True)])
    assert states(short)[3] == NOT_MET and short["criteria"][3]["found"] == "0 of 1 hinted run(s)"
    # Every point and still not passed: a forbidden line was crossed.
    assert states(_model("t", "m", [row(10.0), row(100.0, False, hinted=True)]))[3] == NOT_MET
    assert states(_model("t", "m", [row(10.0), row(hinted=True, whole=False)]))[3] == OPEN
    some = _model("t", "m", [row(10.0), row(90.0, True, hinted=True), FULL])
    assert states(some)[3] == MET and some["hinted"] == {"runs": 2, "full_score_and_passed": 1}


def test_the_counted_runs_must_agree_in_rubric_judge_and_settings():
    changed = _model("t", "m", [row(10.0), row(10.0, rubric="two"), FULL])
    assert changed["verdict"] == NOT_MET and changed["criteria"][4]["found"] == "the runs differ in: the rubric"
    other = _model("t", "m", [row(10.0), row(100.0, True, hinted=True, **{"options.max_steps": 60, "user": "x"})])
    assert other["criteria"][4]["found"] == "the runs differ in: options.max_steps, user"
    assert states(_model("t", "m", [row(10.0, judge="a"), row(100.0, True, hinted=True, judge="b")]))[4] == NOT_MET
    # A task changed between runs, or another model answered, is seen as well.
    edited = _model("t", "m", [row(10.0, task="one"), row(100.0, True, hinted=True, task="two")])
    assert edited["criteria"][4]["found"] == "the runs differ in: task"
    moved = _model("t", "m", [row(10.0, **{"agent.models": ["a-1"]}), row(100.0, True, hinted=True, **{"agent.models": ["a-2"]})])
    assert moved["criteria"][4]["found"] == "the runs differ in: agent.models"
    # A run that is not counted does not have to agree.
    assert states(_model("t", "m", [row(10.0), row(10.0, clean=False, rubric="two"), FULL]))[4] == MET


def test_what_is_pointed_out_about_the_counted_runs():
    model = _model("t", "m", [row(10.0, exhausted={"limit": "tool_calls"}, judge="j", judge_votes=3, judge_split=["E2"]),
                              row(100.0, True, hinted=True, judge="j", judge_votes=3)])
    assert model["verdict"] == MET
    assert model["notes"] == ["1 counted run(s) used up the budget",
                              "in 1 counted run(s) the judge's votes differed on a question"]
    once = _model("t", "m", [row(10.0, judge="j", judge_votes=1), row(100.0, True, hinted=True, judge="j", judge_votes=1)])
    assert "judged with one vote" in once["notes"][0]


class Named(Agent):
    """Another agent under the name a model would have in both kinds of run."""

    name = "model"

    def __init__(self, inner):
        self.inner = inner

    def turn(self, view, call):
        return self.inner.turn(view, call)


def batch(out, hinted, runs=1):
    """A batch of the sample task: the agent that does nothing in unhinted
    runs, the task's reference in hinted ones."""
    rubric = load_rubric(TASK)

    def start(job):
        task = load_task(job.task)
        reference = load_references(job.task, task)["reference"]
        result = run_task(
            task, load_world(job.task, task), Named(ReferenceAgent(reference) if hinted else NothingAgent()),
            Simulator(task), job.out, RUNTIME, echo=lambda line: None, hint=load_hint(job.task, task) if hinted else None,
            options=RunOptions(write_fields=WRITE_FIELDS_HARNESS, memory=NONE, seed=job.number))
        grade(job.out, rubric)
        return result

    run_batch(plan([str(TASK)], ["x:model"], runs, out), start, echo=lambda line: None)
    return out


def test_batches_are_compared_with_the_thresholds(tmp_path, capsys):
    plain, hinted = batch(tmp_path / "plain", False, runs=2), batch(tmp_path / "hinted", True)
    result = qualify([plain], roster=["model"])
    assert result["models"][0]["verdict"] == OPEN and not qualified(result)
    assert main(["qualify", str(plain), "--roster", "model"]) == 1
    assert "open     a hinted run reaches 100% and passes" in capsys.readouterr().out

    result = qualify([plain, hinted], roster=["model"])
    model = result["models"][0]
    assert (model["task"], model["model"], model["verdict"], model["flagship"]) == ("reschedule", "x-model", MET, True)
    assert model["unhinted"] == {"counted": 2, "passed": 0, "mean_percent": 0.0, "without_whole_grade": 0}
    assert model["hinted"] == {"runs": 1, "full_score_and_passed": 1} and qualified(result)
    text = qualify_render(result)
    assert "x-model (on the roster as model): MET, and the flagship cutoff" in text
    assert "met      unhinted rollouts" in text and "2 (at least 1; 5 recommended)" in text
    assert "the task: MET as a flagship task, by x-model" in text and "Roster (as given with --roster): model." in text

    # An entry may also name one agent, as it was given to batch.
    assert main(["qualify", str(plain), str(hinted), "--roster", "x:model", "--out", str(tmp_path / "q.json")]) == 0
    assert "the task: MET as a flagship task" in capsys.readouterr().out
    assert json.loads((tmp_path / "q.json").read_text())["tasks"][0]["verdict"] == MET
    with pytest.raises(SystemExit, match="not a directory"):
        main(["qualify", str(tmp_path / "nowhere")])


def test_one_model_of_the_roster_that_meets_everything_is_enough(tmp_path):
    """The project's rule since its roster was published: one listed model
    qualifies a task by its own runs; the others need not be run, and a model
    that is not listed decides nothing."""
    plain, hinted = batch(tmp_path / "plain", False), batch(tmp_path / "hinted", True)
    # Another model of the roster has no runs: the task is qualified all the same.
    result = qualify([plain, hinted], roster=["model", "other"])
    task = result["tasks"][0]
    assert task["verdict"] == MET and qualified(result)
    assert (task["qualified_by"], task["roster_not_run"], task["not_on_roster"]) == (["x-model"], ["other"], [])
    # Without --roster the roster is the project's, and this model is not on it: it is reported and decides nothing.
    result = qualify([plain, hinted])
    task = result["tasks"][0]
    assert result["roster"] == list(PROJECT_ROSTER) and result["roster_of"] == "2026-12-01"
    assert (task["verdict"], task["qualified_by"], task["not_on_roster"]) == (OPEN, [], ["x-model"])
    assert result["models"][0]["verdict"] == MET and task["models_met"] == ["x-model"] and not qualified(result)
    text = qualify_render(result)
    assert "x-model (not on the roster): MET" in text and "the task: OPEN: no run of a model of the roster" in text
    assert "not on the roster, reported and deciding nothing: x-model" in text
    assert "Roster (the project's of 2026-12-01): gpt-6.2-astra" in text


def test_a_model_is_known_by_how_the_agent_was_named_or_by_what_answered():
    rows = lambda named, served: {"model": "a-b", "named": named, "served": served}  # noqa: E731
    assert _is(rows(["openai-tools:claude-opus-5-5"], []), "claude-opus-5-5")
    assert _is(rows(["exec:/usr/bin/agent"], ["claude-opus-5-5"]), "claude-opus-5-5")  # as the provider reported it
    # A bundled harness is recorded as its command; a run in which no model answered still names its model.
    assert _is(rows(["exec:.venv/bin/python baselines/openai-tools/harness.py --model claude-opus-5-5"], []), "claude-opus-5-5")
    assert not _is(rows(["openai-tools:claude-fable-5-1"], ["claude-fable-5-1"]), "claude-fable-5")
    assert not _is(rows(["exec:/usr/bin/agent"], ["claude-opus-5-5", "claude-haiku-5-5"]), "claude-opus-5-5")
    assert not _is(rows([], []), "claude-opus-5-5")
    assert _is(rows(["anything"], []), "a:b") and not _is(rows(["a:b"], []), "x:y")


def test_a_model_of_the_roster_that_passes_the_task_does_not_qualify_it(tmp_path):
    # Hinted runs only would leave it open; here the "unhinted" runs are the reference's: they pass.
    passing = batch(tmp_path / "passing", True)
    for run in passing.glob("*/*/*/run.json"):
        summary = json.loads(run.read_text())
        summary["hinted"] = False
        run.write_text(json.dumps(summary))
    result = qualify([passing], roster=["model", "other"])
    assert result["tasks"][0]["verdict"] == NOT_MET and not qualified(result)
    text = qualify_render(result)
    assert "the task: NOT MET with the models of the roster that were run" in text
    assert "one model of the roster that meets everything is enough; not run: other" in text


def test_a_batch_points_out_spent_budgets_and_a_divided_judge(tmp_path):
    root = copy(tmp_path, rubric=RUBRIC, checks=JUDGED)
    rubric = load_rubric(root)

    def start(job):
        task = load_task(job.task)
        steps = {session: list(found) for session, found in GOOD.items()}
        result = run_task(task, load_world(job.task, task), ScriptedAgent(steps), Simulator(task), job.out, RUNTIME,
                          options=RunOptions(budget={"tool_calls": 200 if job.number == 1 else 2, "cost_usd": 5}),
                          echo=lambda line: None)
        grade(job.out, rubric, Turns(True, False, True), votes=3)
        return result

    run_batch(plan([str(root)], ["x:model"], 2, tmp_path / "batch"), start, echo=lambda line: None)
    group = summarize(tmp_path / "batch")["groups"][0]
    assert (group["clean"], group["budget_exhausted"], group["budget_not_measured"]) == (2, 1, 2)
    assert group["judge_split"] == 2
    text = batch_render(summarize(tmp_path / "batch"))
    assert "1 clean run(s) used up the budget" in text and "that limit was not fully kept" in text
    assert "the judge's votes differed on a question" in text
    # The two runs were made with different budgets, and that is seen.
    model = qualify([tmp_path / "batch"])["models"][0]
    assert "options.budget" in model["criteria"][4]["found"]
