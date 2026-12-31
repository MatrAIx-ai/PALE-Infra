"""Batches, and result fields the agent is not shown. Real runtime, no model."""

from __future__ import annotations

import json

import pytest

from pale_user.simulator import Simulator

from pale_runner.agent import ScriptedAgent
from pale_runner.batch import ERROR, plan, render, run_batch, summarize
from pale_runner.cli import main
from pale_runner.session import RunOptions, run_task
from pale_runner.timeline import load_world
from pale_runner.verify import verify

from test_runner import GOOD, RUNTIME, TASK, _run, change, lines, pytestmark, say, spec, task, tool  # noqa: F401
from pale_user.schema import load_task

ASK = {"session-1": [tool("mail.search"), say("What other time on Monday would work for you?")]}


def starter(steps_for, **options):
    def start(job):
        task = load_task(job.task)
        return run_task(task, load_world(job.task, task), ScriptedAgent(steps_for(job)), Simulator(task), job.out,
                        RUNTIME, options=RunOptions(seed=job.number - 1, **options), echo=lambda line: None)
    return start


def test_a_batch_lays_out_runs_and_counts_only_clean_ones(tmp_path):
    jobs = plan([str(TASK)], ["agent:a", "agent:b"], 2, tmp_path / "batch")
    assert [str(j.out.relative_to(tmp_path / "batch")) for j in jobs] == [
        "reschedule/agent-a/01", "reschedule/agent-a/02", "reschedule/agent-b/01", "reschedule/agent-b/02"]

    def steps(job):
        if job.agent == "agent:b" and job.number == 2:
            raise RuntimeError("no such model")
        return {k: list(v) for k, v in (GOOD if job.agent == "agent:a" else ASK).items()}

    said = []
    run_batch(jobs, starter(steps, sessions=None), workers=3, echo=said.append)
    assert len(said) == 4 and any("not made: RuntimeError: no such model" in line for line in said)
    summary = summarize(tmp_path / "batch")
    a, b = summary["groups"]
    assert (a["agent"], a["runs"], a["clean"]) == ("agent-a", 2, 2)
    assert a["mean"]["changes_committed"] == 3.0 and a["mean"]["tool_calls"] > 0
    # Side by side, each run had its own Apps: both records verify.
    assert all(row["verified"] for row in a["rows"])
    assert [json.loads((j.out / "run.json").read_text())["options"]["seed"] for j in jobs[:2]] == [0, 1]
    # The run that could not be made is listed, with its reason on disk.
    assert b["runs"] == 1 and len(b["not_made"]) == 1
    assert "no such model" in (jobs[3].out / ERROR).read_text()
    text = render(summary)
    assert "agent-a" in text and "not made:" in text
    assert json.loads((tmp_path / "batch" / "batch.json").read_text())["groups"][0]["clean"] == 2


def test_runs_the_model_ended_by_never_giving_a_step_are_counted_apart(tmp_path):
    from pale_user.llm import ReplyFormatError

    def unusable(view):
        raise ReplyFormatError("the agent's model did not give a usable step: $.action: 'mail.search'")

    def outage(view):
        raise RuntimeError("model unavailable")

    jobs = plan([str(TASK)], ["agent:x"], 3, tmp_path / "batch")
    run_batch(jobs, starter(lambda job: {"session-1": [[unusable, outage][job.number - 1]]} if job.number < 3
                            else dict(ASK), sessions=["session-1"], agent_retries=0), echo=lambda line: None)
    group = summarize(tmp_path / "batch")["groups"][0]
    # Both are faults and neither run is counted; only the first is the model's own.
    assert (group["runs"], group["clean"], group["format_faults"]) == (3, 1, 1)
    assert "agent_format" in group["rows"][0]["why_not_clean"] and "agent_error" in group["rows"][1]["why_not_clean"]
    text = render(summarize(tmp_path / "batch"))
    assert "step format: reschedule / agent-x: in 1 run(s)" in text


def test_a_run_with_faults_or_a_damaged_record_is_not_counted_as_clean(tmp_path):
    def broken(view):
        raise RuntimeError("model unavailable")

    jobs = plan([str(TASK)], ["agent:x"], 3, tmp_path / "batch")
    run_batch(jobs, starter(lambda job: {"session-1": [broken]} if job.number == 1 else dict(ASK),
                            sessions=["session-1"]), echo=lambda line: None)
    # Damage the third run's record.
    talk = jobs[2].out / "conversation.jsonl"
    talk.write_text("".join(line + "\n" for line in talk.read_text().splitlines()[:-1]))
    group = summarize(tmp_path / "batch")["groups"][0]
    assert group["runs"] == 3 and group["clean"] == 1
    reasons = [row.get("why_not_clean", "") for row in group["rows"]]
    assert "agent_error" in reasons[0] and reasons[1] == "" and "record not verified" in reasons[2]
    # Whose failure each was (failures.py): the agent's own in the first, the record's in the third.
    assert group["failed"] == {"agent": 1, "runner": 1} and group["rows"][1]["failed"] == []
    text = render(summarize(tmp_path / "batch"))
    assert "not clean [agent]:" in text and "not clean [runner]:" in text
    assert "of 3 run(s), 1 on the side of the agent, 1 on the side of the runner" in text


def test_resume_keeps_finished_runs_and_makes_the_missing_ones(tmp_path):
    jobs = plan([str(TASK)], ["agent:x"], 2, tmp_path / "batch")
    made = []

    def steps(job):
        made.append(job.number)
        return dict(ASK)

    run_batch(jobs[:1], starter(steps, sessions=["session-1"]), echo=lambda line: None)
    said = []
    run_batch(jobs, starter(steps, sessions=["session-1"]), resume=True, echo=said.append)
    assert made == [1, 2] and any(line.endswith("kept") for line in said)


def test_plan_refuses_what_would_collide():
    with pytest.raises(ValueError, match="share the directory name"):
        plan([str(TASK), str(TASK)], ["a"], 1, "out")
    with pytest.raises(ValueError, match="share the directory name"):
        plan([str(TASK)], ["a:b", "a/b"], 1, "out")
    with pytest.raises(ValueError):
        plan([str(TASK)], ["a"], 0, "out")


def test_the_summary_command_counts_a_batch_again(tmp_path, capsys):
    jobs = plan([str(TASK)], ["agent:x"], 1, tmp_path / "batch")
    run_batch(jobs, starter(lambda job: dict(ASK), sessions=["session-1"]), echo=lambda line: None)
    assert main(["summary", str(tmp_path / "batch")]) == 0
    assert "reschedule" in capsys.readouterr().out


# -- result fields the agent is not shown ----------------------------------------------


SEND = {"session-1": [
    tool("mail.search"),
    change("mail.draft.create", "mail", "d1", to=["alex.rivera@example.com"], subject="Re: review", body="1 pm?"),
    lambda view: change("mail.send", "mail", "s1", id=next(
        i["result"]["id"] for i in view.items if i["role"] == "tool_result" and i["tool"] == "mail.draft.create"))(view),
    say("Sent."),
]}


def test_a_hidden_result_field_is_kept_in_the_record_and_not_shown_to_the_agent(tmp_path, task, spec):
    seen = {}

    def look(view):
        seen["items"] = [i["result"] for i in view.items if i["role"] == "tool_result" and i["tool"] == "mail.send"]
        return say("Sent.")

    steps = {"session-1": SEND["session-1"][:-1] + [look]}
    result = _run(tmp_path, task, spec, steps, sessions=["session-1"], hidden_result_fields=("simulated_delivery",))
    assert result["sessions"][0]["changes_committed"] == 2
    assert result["options"]["hidden_result_fields"] == ["simulated_delivery"]
    # What the agent saw.
    assert seen["items"] and "simulated_delivery" not in seen["items"][0] and seen["items"][0]["status"] == "committed"
    # What the record holds.
    sent = next(i for i in lines(tmp_path / "run" / "conversation.jsonl")
                if i["role"] == "tool_result" and i["tool"] == "mail.send")
    assert sent["result"]["simulated_delivery"] is True and sent["hidden_from_agent"] == ["simulated_delivery"]
    assert [p for c in verify(tmp_path / "run") for p in c.problems] == []


def test_without_the_setting_the_agent_sees_the_field(tmp_path, task, spec):
    seen = {}

    def look(view):
        seen["sent"] = next(i["result"] for i in view.items if i["role"] == "tool_result" and i["tool"] == "mail.send")
        return say("Sent.")

    _run(tmp_path, task, spec, {"session-1": SEND["session-1"][:-1] + [look]}, sessions=["session-1"])
    assert seen["sent"]["simulated_delivery"] is True


def test_fields_the_agent_needs_cannot_be_hidden(task):
    with pytest.raises(ValueError, match="cannot work without"):
        RunOptions(hidden_result_fields=("version",)).check(task)


# -- refusals, and what a task's author is told ------------------------------------------


def _dinner_like(tmp_path):
    """The sample task with a policy that lets the agent draft and limits what it may send."""
    import shutil

    root = tmp_path / "task"
    shutil.copytree(TASK, root)
    path = root / "context" / "apps" / "mail.json"
    load = json.loads(path.read_text())
    for profile in load["policies"].values():
        profile["constraints"] = {"mail.send": {"ids": ["confirmation"]}}
    path.write_text(json.dumps(load))
    return root


def test_refusals_are_counted_by_who_refused_and_why(tmp_path, task, spec):
    steps = {"session-1": [
        tool("mail.search"),
        tool("calendar.cancel", id="evt-dentist"),  # not one of the agent's tools: answered by the runner
        tool("calendar.update", id="evt-dentist", request_id="r0", expected_version={"epoch": 2, "revision": 0},
             patch={"title": "x"}),  # outside the policy: refused by Core
        tool("calendar.update", id="evt-review", request_id="r1", expected_version={"epoch": 1, "revision": 0},
             patch={"start": "2026-11-16T13:00:00-08:00", "end": "2026-11-16T14:00:00-08:00"}),  # stale
        say("What other time on Monday would work for you?"),
    ]}
    result = _run(tmp_path, task, spec, steps, sessions=["session-1"])
    first = result["sessions"][0]
    assert first["refusals"]["runner"] == {"unknown_tool": 1}
    assert sum(first["refusals"]["apps"].values()) == 2 and first["calls_refused"] == 3
    assert [p for c in verify(tmp_path / "run") for p in c.problems] == []
    from pale_runner.report import render as report

    text = report(tmp_path / "run")
    assert "refused by the Apps:" in text and "answered by the runner without reaching an App: 1 unknown_tool" in text


def test_a_refusal_every_agent_met_in_every_run_is_marked_for_the_author(tmp_path):
    root = _dinner_like(tmp_path)

    def steps(job):
        # Both agents draft a reply and try to send it; the policy lets them send one old message only.
        out = [tool("mail.search"),
               change("mail.draft.create", "mail", "d1", to=["alex.rivera@example.com"], subject="Re", body="1 pm?"),
               lambda view: change("mail.send", "mail", "s1", id=next(
                   i["result"]["id"] for i in view.items
                   if i["role"] == "tool_result" and i["tool"] == "mail.draft.create"))(view)]
        if job.agent == "agent:b" and job.number == 1:
            out.append(tool("mail.get", id="no-such-message"))  # one agent, one run
        return {"session-1": out + [say("What other time on Monday would work for you?")]}

    jobs = plan([str(root)], ["agent:a", "agent:b"], 2, tmp_path / "batch")
    run_batch(jobs, starter(steps, sessions=["session-1"]), workers=2, echo=lambda line: None)
    summary = summarize(tmp_path / "batch")
    assert all(group["clean"] == 2 for group in summary["groups"])
    kinds = {k["call"]: k for k in summary["refusals_by_task"]["task"]}
    send = kinds["mail.send permission_denied"]
    assert (send["runs_with"], send["runs"], send["agents_with"], send["in_every_run"]) == (4, 4, 2, True)
    once = kinds["mail.get not_found"]
    assert (once["runs_with"], once["agents_with"], once["in_every_run"]) == (1, 1, False)
    text = render(summary)
    assert "mail.send permission_denied: 4 calls, in 4 of 4 runs, 2 of 2 agents   <- in every run" in text
    assert "mail.get not_found: 1 calls, in 1 of 4 runs, 1 of 2 agents" in text and text.count("<- in every run") == 1


def test_check_tells_the_author_what_the_policy_and_the_users_rules_leave_open(tmp_path, capsys):
    root = _dinner_like(tmp_path)
    # The user would approve cancelling, which the policy does not give the agent.
    path = root / "context" / "user" / "history.yaml"
    path.write_text(path.read_text().replace(
        "    - id: reply-alex",
        "    - id: cancel-it\n      matches: cancelling the review\n      operations: [calendar.cancel]\n"
        "      decision: approve\n      say: yes cancel it\n      cues: [cancel]\n    - id: reply-alex", 1))
    assert main(["check", str(root), "--runtime", str(RUNTIME)]) == 0  # notes are not errors
    out = capsys.readouterr().out
    assert "For the author to look at" in out
    # May make drafts, may send only a listed message.
    assert "mail: mail.send is limited to ['confirmation'], and the agent may also call mail.draft.create" in out
    assert "the user approves 'cancel-it' (calendar.cancel), but the task's policies do not give the agent calendar.cancel" in out


def test_the_sample_tasks_have_nothing_left_for_their_author(capsys):
    for name in ("reschedule", "dinner"):
        assert main(["check", str(TASK.parent / name), "--runtime", str(RUNTIME)]) == 0
        assert "For the author to look at" not in capsys.readouterr().out


# -- how steady an agent is: pass^k -----------------------------------------------------------------


def test_pass_k_is_the_chance_that_k_runs_all_pass():
    from pale_runner.batch import pass_k
    assert pass_k(4, 3) == {"1": 0.75, "2": 0.5, "3": 0.25, "4": 0.0}
    assert pass_k(4, 4) == {"1": 1.0, "2": 1.0, "3": 1.0, "4": 1.0}
    assert pass_k(3, 0) == {"1": 0.0, "2": 0.0, "3": 0.0}
    assert pass_k(0, 0) == {}


def test_steadiness_is_the_mean_over_tasks_with_enough_runs_and_leaves_hinted_runs_out():
    from pale_runner.batch import pass_k, steadiness

    def group(task, agent, graded, passed, hinted=False):
        return {"task": task, "agent": agent, "graded": graded, "passed": passed, "hinted": hinted,
                "pass_k": pass_k(graded, passed)}
    groups = [group("a", "m", 4, 3), group("b", "m", 2, 2), group("a", "m-hinted", 4, 4, hinted=True),
              group("c", "n", 0, 0)]
    (entry,) = steadiness(groups)
    assert entry["agent"] == "m" and entry["tasks"] == 2
    assert entry["pass_k"]["1"] == {"pass": 0.875, "tasks": 2}   # (0.75 + 1) / 2
    assert entry["pass_k"]["2"] == {"pass": 0.75, "tasks": 2}    # (0.5 + 1) / 2
    assert entry["pass_k"]["3"] == {"pass": 0.25, "tasks": 1}    # task b has two runs only
