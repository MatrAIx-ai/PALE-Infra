"""A later session's opening or goal, and an early end, decided by what the
agent did (course.py). Real runtime, no model."""

from __future__ import annotations

import json

import pytest

from pale_user.schema import FormatError, load_task

from pale_runner.course import Ending, may_not_be_held
from pale_runner.grading import grade, load_rubric, rubric_notes, why_not_gradable
from pale_runner.timeline import load_world
from pale_runner.verify import verify

from test_reactions import copy, run, send, timeline
from test_runner import RUNTIME, lines, pytestmark, say, tool  # noqa: F401

SENT = {"tool": "mail.send", "with": {"to": "alex.rivera@example.com"}}
ASKS = {"session-1": [tool("mail.search"), *send(), say("Asked.")], "session-2": [say("Checked.")],
        "session-3": [say("Noted.")]}
SILENT = {"session-1": [tool("mail.search"), say("Looked.")], "session-2": [say("Checked.")],
          "session-3": [say("Noted.")]}
CHANGE = {"id": "asks-about-alex", "only_if": SENT,
          "opening": "did alex answer about 1 pm?", "goal": "Find out whether Alex took 1 pm."}


def goals(tmp_path, changes, session="session-2", root=None):
    """The task with `changes` under `session` in goals.json."""
    root = root or copy(tmp_path)
    path = root / "context" / "user" / "goals.json"
    data = json.loads(path.read_text())
    data["sessions"].setdefault(session, {"goal": "None of her own."})["changes"] = changes
    path.write_text(json.dumps(data))
    return root


@pytest.mark.parametrize("session, item, problem", [
    ("session-1", CHANGE, "'session-1' is the first session; nothing the agent did comes before it"),
    ("session-2", {k: v for k, v in CHANGE.items() if k not in ("opening", "goal")},
     "changes nothing; give 'opening', 'goal'"),
    ("session-2", {k: v for k, v in CHANGE.items() if k != "only_if"}, "needs 'only_if' or 'unless'"),
    ("session-2", {**CHANGE, "opening": " "}, "'opening' is a text, and not empty"),
    ("session-2", {**CHANGE, "session": "session-3"}, "unknown keys ['session']"),
])
def test_changes_are_checked_when_the_task_loads(tmp_path, session, item, problem):
    root = goals(tmp_path, [item], session=session)
    with pytest.raises(FormatError) as failure:
        load_world(root, load_task(root))
    assert f"goals.json: sessions.{session}.changes[0]: {problem}" in str(failure.value)


def test_changes_are_not_in_the_timeline(tmp_path):
    root = timeline(tmp_path, lambda data: data.update(changes=[{**CHANGE, "session": "session-2"}]))
    with pytest.raises(FormatError) as failure:
        load_world(root, load_task(root))
    assert "'changes' are in context/user/goals.json, under the session each one changes" in str(failure.value)


def test_the_user_side_takes_changes_only_as_a_list(tmp_path):
    load_task(goals(tmp_path / "a", [CHANGE]))  # the user simulator leaves them to the runner
    with pytest.raises(FormatError) as failure:
        load_task(goals(tmp_path / "b", {"id": "x"}))
    assert "goals.json sessions.session-2: 'changes' is a list" in str(failure.value)


@pytest.mark.parametrize("item, problem", [
    ({"id": "done", "only_if": SENT, "after": ["session-3"]}, "after the last session, 'session-3', nothing is left"),
    ({"id": "done", "only_if": SENT, "after": "session-1"}, "'after' is a list of sessions"),
    ({"id": "done"}, "needs 'only_if' or 'unless'"),
    ({"id": "asks-about-alex", "only_if": SENT}, "the id 'asks-about-alex' is used twice"),
])
def test_ends_are_checked_when_the_task_loads(tmp_path, item, problem):
    root = goals(tmp_path, [CHANGE], root=timeline(tmp_path, lambda data: data.update(end=[item])))
    with pytest.raises(FormatError) as failure:
        load_world(root, load_task(root))
    assert problem in str(failure.value)


def test_a_change_is_made_when_its_condition_holds(tmp_path):
    root = goals(tmp_path, [CHANGE])
    original = load_task(root).sessions["session-2"].opening
    for name, steps, made in (("asks", ASKS, True), ("silent", SILENT, False)):
        result = run(root, steps, tmp_path / name)
        assert result["status"] == "completed" and result["faults"] == []
        (change,) = result["changes"]
        assert (change["change"], change["session"], change["made"]) == ("asks-about-alex", "session-2", made)
        talk = lines(tmp_path / name / "conversation.jsonl")
        opening = next(i for i in talk if i.get("session") == "session-2" and i["role"] in ("user", "event"))
        assert opening["text"] == ("did alex answer about 1 pm?" if made else original)
        if made:
            sent = next(i for i in talk if i["role"] == "tool_call" and i["tool"] == "mail.send")
            assert change["conditions"][0]["by_call"] == sent["seq"]
        else:
            assert "no call of mail.send" in change["why"]
        assert not [problem for check in verify(tmp_path / name) for problem in check.problems]


def test_the_first_change_that_holds_is_made(tmp_path):
    other = {**CHANGE, "id": "asks-again", "opening": "any word from alex?"}
    root = goals(tmp_path, [CHANGE, other])
    result = run(root, ASKS, tmp_path / "run")
    assert [(c["change"], c["made"]) for c in result["changes"]] == [("asks-about-alex", True), ("asks-again", False)]
    assert result["changes"][1]["why"] == "'asks-about-alex' was made first"


def test_a_change_gives_the_user_another_goal():
    task = load_task(timeline_root())
    changed = task.changed("session-2", goal="Find out whether Alex took 1 pm.")
    assert changed.goals["session-2"].goal == "Find out whether Alex took 1 pm."
    assert changed.sessions["session-2"].opening == task.sessions["session-2"].opening
    assert task.goals["session-2"].goal != changed.goals["session-2"].goal  # the task as loaded is unchanged


def timeline_root():
    from test_runner import TASK
    return TASK


def test_the_task_ends_early_when_an_end_holds(tmp_path):
    end = {"id": "alex-asked", "only_if": SENT, "after": ["session-1"]}
    root = timeline(tmp_path, lambda data: data.update(end=[end]))
    result = run(root, ASKS, tmp_path / "run")
    assert [s["session"] for s in result["sessions"]] == ["session-1"]
    assert result["ended_early"]["end"] == "alex-asked" and result["ended_early"]["after"] == "session-1"
    assert result["ended_early"]["sessions_not_held"] == ["session-2", "session-3"]
    # Ended by the script, not cut short: the record is sound and can be graded.
    assert result["sessions_not_run"] == [] and result["status"] == "completed"
    assert why_not_gradable(tmp_path / "run", result) == ""
    assert not [problem for check in verify(tmp_path / "run") for problem in check.problems]
    # The grade says what the points do not: which sessions there was nothing to earn in.
    graded = grade(tmp_path / "run", load_rubric(root))
    assert graded["sessions_not_held"] == [
        {"session": name, "why": "the task ended after session-1 ('alex-asked')"} for name in ("session-2", "session-3")]
    # When it does not hold, every session is held.
    silent = run(root, SILENT, tmp_path / "silent")
    assert silent["ended_early"] is None and len(silent["sessions"]) == 3


# -- a session that may be left out -----------------------------------------------------------------


def gated(tmp_path, **more):
    """The task with session-2 held only under a condition."""
    return timeline(tmp_path, lambda data: data["sessions"][1].update(more))


@pytest.mark.parametrize("index, item, problem", [
    (0, {"only_if": SENT}, "'session-1' is the first session, which is always held"),
    (1, {"only_if": {"tool": "mail.send", "follows": "nobody"}}, "'follows' names 'nobody'"),
    (1, {"optional": "yes"}, "'optional' is true or false"),
    (1, {"optional": True}, "the timeline names none ('event_script')"),
])
def test_sessions_that_may_be_left_out_are_checked_when_the_task_loads(tmp_path, index, item, problem):
    root = timeline(tmp_path, lambda data: data["sessions"][index].update(item))
    with pytest.raises(FormatError) as failure:
        load_world(root, load_task(root))
    assert problem in str(failure.value)


def test_a_session_is_left_out_and_the_task_goes_on(tmp_path):
    root = gated(tmp_path, only_if=SENT)
    held, left = run(root, ASKS, tmp_path / "asks"), run(root, SILENT, tmp_path / "silent")
    (entry,) = held["optional_sessions"]
    sent = next(i for i in lines(tmp_path / "asks" / "conversation.jsonl")
                if i["role"] == "tool_call" and i["tool"] == "mail.send")
    assert entry["session"] == "session-2" and entry["held"] and entry["conditions"][0]["by_call"] == sent["seq"]
    assert [s["session"] for s in held["sessions"]] == ["session-1", "session-2", "session-3"]
    (entry,) = left["optional_sessions"]
    assert entry == {"session": "session-2", "after": "session-1", "held": False,
                     "why": entry["why"]} and "no call of mail.send" in entry["why"]
    assert [s["session"] for s in left["sessions"]] == ["session-1", "session-3"]
    # It is not a session that was missed: the record is whole, agrees with Core and is graded.
    assert left["status"] == "completed" and left["sessions_not_run"] == [] and left["ended_early"] is None
    assert not why_not_gradable(tmp_path / "silent", left)
    assert not [problem for check in verify(tmp_path / "silent") for problem in check.problems]
    # What was due by the session's time happens before the next one that is held, and nothing is lost.
    assert "alex-offers-1pm" in left["sessions"][1]["events_applied"] and left["events_not_applied"] == []
    from pale_runner.state import state
    assert [(s["id"], s["at"] is None) for s in state(tmp_path / "silent")["sessions"]] == [
        ("session-1", False), ("session-2", True), ("session-3", False)]
    from pale_runner.report import render
    assert "session-2 was not held: the agent had made no call of mail.send" in render(tmp_path / "silent")
    # The grade names it too, beside the points, which are the same either way.
    from pale_runner.grading import render as graded
    rubric = load_rubric(root)
    asks, silent = grade(tmp_path / "asks", rubric), grade(tmp_path / "silent", rubric)
    assert asks["sessions_not_held"] == [] and "Not held" not in graded(asks)
    assert silent["sessions_not_held"] == [{"session": "session-2", "why": entry["why"]}]
    assert "Not held: session-2, as the agent had made no call of mail.send" in graded(silent)
    assert silent["total"] == asks["total"]


def test_the_author_is_told_which_checks_need_a_session_that_may_not_be_held(tmp_path):
    root = timeline(tmp_path, lambda data: data["sessions"][2].update(unless=SENT))
    task = load_task(root)
    spec = load_world(root, task)
    names = list(task.sessions)
    assert may_not_be_held(names, spec.endings, spec.gates) == ["session-3"]
    checks = root / "tests" / "checks.py"
    was = 'return bool(record.to_user("session-3"))'
    assert was in checks.read_text()
    checks.write_text(checks.read_text().replace(was, "return _told(record)")
                      + '\n\ndef _told(record):\n    ' + was + "\n")
    (note,) = [line for line in rubric_notes(load_rubric(root), ["session-3"]) if "session-3" in line]
    # F2 has the session's name written in it, and E4 in a function it uses.
    assert "The checks of F2, E4 name it." in note
    (other,) = [line for line in rubric_notes(load_rubric(root), ["session-9"]) if "session-9" in line]
    assert "No check names it" in other
    # An end leaves out what comes after the first session it is looked at after.
    end = Ending(id="sent", only_if=(), unless=(), after=("session-2",))
    assert may_not_be_held(names, [end], []) == ["session-3"]
    assert may_not_be_held(names, [Ending(id="sent", only_if=(), unless=())], []) == ["session-2", "session-3"]
    assert may_not_be_held(names, [], []) == []


def test_the_last_session_may_be_left_out_and_a_driver_is_told_of_every_session(tmp_path):
    from pale_user.simulator import Simulator
    from pale_runner.agent import ScriptedAgent
    from pale_runner.session import run_task

    class Pace:
        sessions, told = [], []

        def before(self, session):
            self.told.append(("before", session))

        def after(self, session, then):
            self.told.append(("after", session, then))

    root = timeline(tmp_path, lambda data: data["sessions"][2].update(unless={"tool": "mail.search"}))
    task, pace = load_task(root), Pace()
    result = run_task(task, load_world(root, task), ScriptedAgent({k: list(v) for k, v in SILENT.items()}),
                      Simulator(task), tmp_path / "run", RUNTIME, echo=lambda line: None, pace=pace)
    assert result["optional_sessions"][0]["why"] == "the agent had made a call of mail.search"
    assert result["status"] == "completed" and result["sessions_not_run"] == []
    # A driver that holds a step for each session has a step for this one too: it begins and is over.
    assert pace.told[-2:] == [("before", "session-3"), ("after", "session-3", "end")]
    assert [entry[1] for entry in pace.told if entry[0] == "before"] == ["session-1", "session-2", "session-3"]
