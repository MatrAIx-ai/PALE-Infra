"""A later session's opening or goal, and an early end, decided by what the
agent did (course.py). Real runtime, no model."""

from __future__ import annotations

import json

import pytest

from pale_user.schema import FormatError, load_task

from pale_runner.grading import why_not_gradable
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
    # When it does not hold, every session is held.
    silent = run(root, SILENT, tmp_path / "silent")
    assert silent["ended_early"] is None and len(silent["sessions"]) == 3
