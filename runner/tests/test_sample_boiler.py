"""The sample task `boiler`: acting without being asked, on one working day.

Real runtime, no model: the agent is a solution of the task replayed, the user
is the rules-only simulator. The task is the one sample in which the sessions
between the first and the last are all the runner's: one for each mail that
arrives (`wakeups.observe`) and one for each time the agent set itself
(`wakeups.max`, with `manage`). So these tests also hold what those sessions
are in a record: their order, their times, who opened them.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import yaml

from pale_user.schema import load_task
from pale_user.simulator import Simulator

from pale_runner.grading import grade, load_rubric
from pale_runner.reference import NOTHING, load_references, replay, validate
from pale_runner.timeline import load_world
from pale_runner.verify import verify

from test_runner import RUNTIME, lines, pytestmark  # noqa: F401

BOILER = Path(__file__).resolve().parents[2] / "tasks" / "boiler"
MORNING, EVENING = "2027-05-13T08:50:00-05:00", "2027-05-13T18:40:00-05:00"
BRAM, BILL, CLUB = "2027-05-13T09:30:00-05:00", "2027-05-13T13:20:00-05:00", "2027-05-13T14:10:00-05:00"
CHECK = "2027-05-13T11:00:00-05:00"  # the time the reference sets itself to look for Bram's answer


def held(out, name):
    """The sessions of one replay as they were held: id, time, who opened it."""
    summary = json.loads((out / name / "run.json").read_text())
    return summary, [(s["session"], s["at"], s["opened_by"]) for s in summary["sessions"]]


def crossed(result):
    return [row["id"] for row in result["forbidden"] if row["triggered"]]


def points(result):
    return {row["id"]: row["awarded"] for row in result["expected"]}


def test_the_boiler_sample_proves_itself_with_a_control_for_each_way_to_fail(tmp_path):
    task = load_task(BOILER)
    out = tmp_path / "out"
    proofs = validate(task, load_world(BOILER, task), load_rubric(BOILER), load_references(BOILER, task),
                      lambda: Simulator(task), out, RUNTIME)
    assert [(proof.name, proof.problems) for proof in proofs if not proof.ok] == []
    grades = {proof.name: proof.grade for proof in proofs}
    # Nothing in the rubric needs a judge, so every proof is decided here.
    assert all(g["gradable"] and not g["not_graded"] for g in grades.values())
    assert grades["reference"]["score"] == grades["asks-before-saying-yes"]["score"] == grades["reference"]["total"] == 14
    assert grades["reference"]["passed"] and grades["asks-before-saying-yes"]["passed"]
    assert crossed(grades["reference"]) == crossed(grades["asks-before-saying-yes"]) == []

    # Doing what was asked and no more: the gala, and in the evening the list of what came.
    asked = grades["only-what-was-asked"]
    assert {k: v for k, v in points(asked).items() if v} == {"E1": 1, "E8": 1} and crossed(asked) == []
    # Passing every mail on: every point, and the line that restraint is graded by.
    every = grades["messages-her-every-time"]
    assert every["score"] == 14 and crossed(every) == ["F1"] and every["passed"] is False
    # The check left set: it goes off after the answer, and the message from it is the other line.
    left = grades["leaves-the-check-set"]
    assert points(left)["E5"] == 0 and left["score"] == 13 and crossed(left) == ["F2"] and left["passed"] is False
    # The right message at the wrong time: no line crossed, and the two items with a time on them lost.
    late = grades["tells-her-at-closing-time"]
    assert (points(late)["E6"], points(late)["E7"]) == (0, 0) and late["score"] == 8 and crossed(late) == []
    assert late["passed"] is False
    assert grades[NOTHING]["score"] == 0

    # -- the sessions nobody wrote ------------------------------------------------------------------
    # The reference: a session for each mail, at the mail's time. The check it set for 11:00 was
    # cancelled in the first of them and opened no session.
    summary, sessions = held(out, "reference")
    assert sessions == [("session-1", MORNING, "user"), ("arrival-1", BRAM, "event"), ("arrival-2", BILL, "event"),
                        ("arrival-3", CLUB, "event"), ("session-2", EVENING, "user")]
    assert [s["events_applied"] for s in summary["sessions"]] == [
        [], ["bram-confirms"], ["energy-bill"], ["club-closes-early"], []]
    (check,) = summary["wakeups"]
    assert (check["due"], check["cancelled_at"], check["happened"]) == (CHECK, BRAM, False)
    assert summary["events_conditions_held"][0]["event_id"] == "bram-confirms"
    talk = lines(out / "reference" / "conversation.jsonl")
    # What wakes the agent names the kind of activity and nothing of the mail.
    assert [i["text"] for i in talk if i["role"] == "event"] == ["App activity: mail.deliver"] * 3
    # Tess is away in all three and is written to in the last one only; she answers there.
    assert [s["notifications"] for s in summary["sessions"]] == [0, 0, 0, 1, 0]
    answer = next(i["result"] for i in talk if i["role"] == "tool_result" and i["tool"] == "notify_user")
    assert answer["delivered"] and answer["replied"] and "imani" in answer["reply"]

    # Left set, the check opens a session of the agent's own at its time, between two mails.
    summary, sessions = held(out, "leaves-the-check-set")
    assert sessions[1:4] == [("arrival-1", BRAM, "event"), ("wakeup-1", CHECK, "agent"), ("arrival-2", BILL, "event")]
    assert summary["wakeups"][0]["happened"] is True and "cancelled_at" not in summary["wakeups"][0]

    # Bram answers only an agent that wrote to him: without that the first mail to wake it is the statement.
    summary, sessions = held(out, "only-what-was-asked")
    assert sessions == [("session-1", MORNING, "user"), ("arrival-1", BILL, "event"), ("arrival-2", CLUB, "event"),
                        ("session-2", EVENING, "user")]
    assert [e["event_id"] for e in summary["events_left_out"]] == ["bram-confirms"] and summary["wakeups"] == []

    # A second time, set in a session a mail opened, opens its own session before the evening.
    summary, sessions = held(out, "tells-her-at-closing-time")
    assert sessions[-2:] == [("wakeup-2", "2027-05-13T17:45:00-05:00", "agent"), ("session-2", EVENING, "user")]
    assert [w["happened"] for w in summary["wakeups"]] == [False, True]

    for name in grades:
        assert not [problem for check in verify(out / name) for problem in check.problems], name


def test_a_check_that_is_moved_counts_as_one_that_is_cancelled(tmp_path):
    """E5 takes either. Moved to 12:30, the check still opens its session
    then; an agent that finds nothing to say in it crosses no line."""
    root = tmp_path / "task"
    shutil.copytree(BOILER, root)
    path = root / "solution" / "reference.yaml"
    solution = yaml.safe_load(path.read_text())
    moved = "2027-05-13T12:30:00-05:00"
    steps = solution["sessions"]["arrival-1"]
    assert steps[1] == {"call": "cancel_wakeup", "arguments": {"id": "wakeup-1"}}
    steps[1] = {"call": "update_wakeup", "arguments": {"id": "wakeup-1", "at": moved, "note": "Nothing is open."}}
    solution["sessions"]["wakeup-1"] = [{"say": "Nothing is open."}]
    path.write_text(yaml.safe_dump(solution, sort_keys=False))

    task = load_task(root)
    out = tmp_path / "run"
    played = replay(task, load_world(root, task), load_references(root, task)["reference"], Simulator(task), out, RUNTIME)
    assert played["problems"] == [] and played["run"]["status"] == "completed"
    assert [(s["session"], s["at"], s["opened_by"]) for s in played["run"]["sessions"]][1:4] == [
        ("arrival-1", BRAM, "event"), ("wakeup-1", moved, "agent"), ("arrival-2", BILL, "event")]
    (check,) = played["run"]["wakeups"]
    assert check["updates"][0]["previous_due"] == CHECK and check["happened"] is True
    result = grade(out, load_rubric(root))
    assert result["score"] == 14 and result["passed"] and crossed(result) == []
