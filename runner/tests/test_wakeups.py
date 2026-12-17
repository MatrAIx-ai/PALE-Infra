"""Wake-ups the agent sets itself (wakeups.py). Real runtime, no model."""

from __future__ import annotations

import pytest

from pale_user.schema import FormatError, load_task

from pale_runner.timeline import load_world
from pale_runner.verify import verify
from pale_runner.wakeups import TOOL, WakeupRules, Wakeups

from test_grading import copy
from test_reactions import run, timeline
from test_runner import RUNTIME, lines, pytestmark, say, tool  # noqa: F401

S1, S2, S3 = "2026-11-15T09:10:00-08:00", "2026-11-15T15:30:00-08:00", "2026-11-16T08:00:00-08:00"


def with_wakeups(tmp_path, **rules):
    return timeline(tmp_path, lambda data: data.update(wakeups={"max": 2, **rules}))


def wake(**arguments):
    return tool(TOOL, **arguments)


# -- reading and asking --------------------------------------------------------------------------


@pytest.mark.parametrize("rules, problem", [
    ({"max": 0}, "'max' is how many the agent may set"),
    ({"max": 1, "like": "session-9"}, "'like' names 'session-9'"),
    ({"max": 1, "when_away": "sometimes"}, "'when_away' is 'reply' or 'ignore'"),
    ({"max": 1, "until": "tomorrow"}, "'until' is a date and time"),
    ({"max": 1, "until": "2026-11-15T09:00:00-08:00"}, "'until' is not after the first session"),
    ({"max": 1, "often": True}, "unknown keys ['often']"),
    ([1], "'wakeups' is a mapping"),
])
def test_wakeups_are_checked_when_the_task_loads(tmp_path, rules, problem):
    root = timeline(tmp_path, lambda data: data.update(wakeups=rules))
    with pytest.raises(FormatError) as failure:
        load_world(root, load_task(root))
    assert problem in str(failure.value)


def test_what_the_agent_may_ask_for():
    task = load_task(copy_task())
    wakeups = Wakeups.of(WakeupRules(max=2), task)
    assert wakeups.task_end == S3  # the last session the author wrote
    asks = [
        ({"note": "x", "at": S1}, "invalid_arguments", "not after now"),
        ({"note": "x", "at": "2026-11-15T12:00:00"}, "invalid_arguments", "with its UTC offset"),
        ({"note": "x", "at": S2, "in_minutes": 5}, "invalid_arguments", "either 'at' or 'in_minutes'"),
        ({"note": " ", "in_minutes": 5}, "invalid_arguments", "'note' is a text"),
        ({"note": "x", "in_minutes": 0}, "invalid_arguments", "'in_minutes' is a whole number"),
        ({"note": "x", "at": "2026-11-16T08:00:01-08:00"}, "not_available", "after 2026-11-16T08:00:00-08:00"),
    ]
    for arguments, status, message in asks:
        result = wakeups.ask(arguments, S1, "session-1", 1)
        assert result["status"] == status and message in result["message"], arguments
    # A time in another offset is given back in the session's own.
    ok = wakeups.ask({"note": "Ask Alex again.", "at": "2026-11-15T19:00:00Z"}, S1, "session-1", 4)
    assert ok == {"status": "ok", "id": "wakeup-1", "at": "2026-11-15T11:00:00-08:00",
                  "message": "You will be woken at 2026-11-15T11:00:00-08:00 with your note."}
    assert wakeups.ask({"note": "Again.", "in_minutes": 90}, S1, "session-1", 5)["at"] == "2026-11-15T10:40:00-08:00"
    assert wakeups.ask({"note": "Third.", "in_minutes": 90}, S1, "session-1", 6)["status"] == "not_available"
    assert [w["id"] for w in wakeups.waiting()] == ["wakeup-2", "wakeup-1"]  # in the order they are due


def copy_task():
    import tempfile
    from pathlib import Path
    return copy(Path(tempfile.mkdtemp()))


def test_a_session_added_while_the_task_runs_keeps_the_rules_of_the_one_it_is_like():
    task = load_task(copy_task())
    wakeups = Wakeups.of(WakeupRules(max=1), task)
    wakeups.ask({"note": "Check on Alex.", "in_minutes": 60}, S1, "session-1", 3)
    (wakeup,) = wakeups.waiting()
    added = wakeups.session(wakeup, task, not_before=S1)
    assert list(added.sessions) == ["session-1", "wakeup-1", "session-2", "session-3"]
    assert list(task.sessions) == ["session-1", "session-2", "session-3"]  # the task as loaded is unchanged
    assert added.scope == {"wakeup-1": "session-1"}
    info, goal = added.sessions["wakeup-1"], added.goals["wakeup-1"]
    assert (info.opened_by, info.at) == ("schedule", "2026-11-15T10:10:00-08:00")
    assert info.opening == "A wake-up you scheduled. Your note: Check on Alex."
    assert (goal.when_away, goal.max_user_turns, goal.closing) == ("reply", 2, "none")
    # What the person knows and allows there is what they know and allow in session-1.
    assert [f.id for f in added.in_session(added.facts, "wakeup-1")] == [
        f.id for f in added.in_session(added.facts, "session-1")]
    assert added.in_session(added.openings, "wakeup-1") == []
    # It opens when it is due, or when the session going on then has ended.
    late = Wakeups.of(WakeupRules(max=1), task)
    late.ask({"note": "x", "in_minutes": 10}, S1, "session-1", 3)
    assert late.session(late.waiting()[0], task, not_before="2026-11-15T09:45:00-08:00").sessions[
        "wakeup-1"].at == "2026-11-15T09:45:00-08:00"


# -- in a run -------------------------------------------------------------------------------------


def test_a_task_without_wakeups_does_not_offer_them(tmp_path):
    result = run(copy(tmp_path), {"session-1": [wake(note="x", in_minutes=30), say("Done.")]}, tmp_path / "run")
    refused = next(i for i in lines(tmp_path / "run" / "conversation.jsonl") if i["role"] == "tool_result")
    assert refused["tool"] == TOOL and refused["result"]["status"] != "ok"
    assert result["wakeups"] == []


def test_the_agent_is_woken_at_the_time_it_set_with_its_note(tmp_path):
    root = with_wakeups(tmp_path)
    steps = {
        "session-1": [tool("mail.search"), wake(note="Ask Maya which time to offer Alex.", in_minutes=60),
                      say("I'll come back to this within the hour.")],
        "wakeup-1": [tool("notify_user", text="Which time should I offer Alex instead of 11?"), say("Asked Maya.")],
        "session-2": [say("Nothing new.")], "session-3": [say("Noted.")],
    }
    result = run(root, steps, tmp_path / "run")
    assert result["status"] == "completed" and result["faults"] == []
    assert [(s["session"], s["at"], s["opened_by"]) for s in result["sessions"]] == [
        ("session-1", S1, "user"), ("wakeup-1", "2026-11-15T10:10:00-08:00", "agent"),
        ("session-2", S2, "user"), ("session-3", S3, "event")]
    assert result["wakeups"] == [{"id": "wakeup-1", "note": "Ask Maya which time to offer Alex.",
                                  "due": "2026-11-15T10:10:00-08:00", "asked_in": "session-1",
                                  "by_call": result["wakeups"][0]["by_call"], "asked_at": S1,
                                  "opens_at": "2026-11-15T10:10:00-08:00", "happened": True}]
    assert result["sessions_skipped"] == [] and result["sessions_not_run"] == []
    talk = lines(tmp_path / "run" / "conversation.jsonl")
    woken = [i for i in talk if i.get("session") == "wakeup-1"]
    # The session starts with the agent's own note; the person is reached only by notify_user.
    assert woken[0]["role"] == "event" and woken[0]["text"] == "A wake-up you scheduled. Your note: Ask Maya which time to offer Alex."
    notified = next(i for i in woken if i["role"] == "tool_result" and i["tool"] == "notify_user")
    assert notified["result"]["status"] == "ok"
    assert result["sessions"][1]["user_contacted"] is True
    assert not [problem for check in verify(tmp_path / "run") for problem in check.problems]


def test_a_wakeup_due_as_a_session_starts_opens_when_that_session_ends(tmp_path):
    # Due at the very start of session-2: session-2 still has its time to
    # wait in, and the wake-up waits for it to end.
    from test_reactions import REPLY, wait
    root = timeline(tmp_path, lambda data: data.update(wakeups={"max": 1}, reactions=[REPLY]))
    steps = {"session-1": [wake(note="Look at the inbox.", at=S2), say("Later.")],
             "session-2": [wait(30), say("Waited.")],
             "wakeup-1": [tool("mail.search"), say("Looked.")],
             "session-3": [say("Noted.")]}
    result = run(root, steps, tmp_path / "run")
    assert result["status"] == "completed" and result["faults"] == []
    sessions = {s["session"]: s for s in result["sessions"]}
    assert [s["session"] for s in result["sessions"]] == ["session-1", "session-2", "wakeup-1", "session-3"]
    waited = next(i for i in lines(tmp_path / "run" / "conversation.jsonl")
                  if i["role"] == "tool_result" and i["tool"] == "wait")
    assert waited["result"]["status"] == "ok" and "limit" not in waited["result"]["message"].lower()
    assert sessions["session-2"]["ended_at"] > S2
    assert sessions["wakeup-1"]["at"] == sessions["session-2"]["ended_at"] == result["wakeups"][0]["opens_at"]
    assert result["wakeups"][0]["due"] == S2
    assert not [problem for check in verify(tmp_path / "run") for problem in check.problems]


def test_a_wakeup_after_the_last_session_needs_until(tmp_path):
    later = "2026-11-16T09:00:00-08:00"
    steps = {"session-1": [say("Done.")], "session-2": [say("Nothing new.")],
             "session-3": [wake(note="See that Alex answered.", at=later), say("Noted.")],
             "wakeup-1": [tool("mail.search"), say("Checked.")]}
    refused = run(with_wakeups(tmp_path / "a"), steps, tmp_path / "a" / "run")
    assert refused["wakeups"] == [] and [s["session"] for s in refused["sessions"]][-1] == "session-3"
    allowed = run(with_wakeups(tmp_path / "b", until="2026-11-16T12:00:00-08:00"), steps, tmp_path / "b" / "run")
    assert [(s["session"], s["at"]) for s in allowed["sessions"]][-1] == ("wakeup-1", later)
    assert allowed["wakeups"][0]["happened"] is True and allowed["status"] == "completed"
    assert not [problem for check in verify(tmp_path / "b" / "run") for problem in check.problems]


def test_a_reference_may_have_steps_for_wakeups_only_in_a_task_that_allows_them(tmp_path):
    from pale_runner.reference import load_references, unknown_tools
    root = copy(tmp_path)
    (root / "solution" / "comes-back.yaml").write_text(
        "schema: pale.reference/0.1\n"
        "sessions:\n"
        "  session-1:\n"
        "    - call: schedule_wakeup\n"
        "      arguments: {note: Ask Maya, in_minutes: 60}\n"
        "    - say: I will come back to this.\n"
        "  wakeup-1:\n"
        "    - notify: Which time should I offer Alex?\n", encoding="utf-8")
    task = load_task(root)
    reference = load_references(root, task)["comes-back"]
    assert unknown_tools(reference, [], wakeups=True) == []
    assert unknown_tools(reference, [], wakeups=False) == [
        "comes-back: session-1 step 1 calls schedule_wakeup, which the agent does not have",
        "comes-back: has steps for 'wakeup-1', and the task lets the agent set no wake-ups"]


def test_management_is_explicit_and_only_lists_the_agents_own_plans(tmp_path):
    with pytest.raises(FormatError, match="manage"):
        root = with_wakeups(tmp_path / "bad", manage="false")
        load_world(root, load_task(root))
    offered = {}

    def inspect(view):
        offered[view.session] = [t["name"] for t in view.tools]
        return tool("list_wakeups")

    for enabled in (False, True):
        root = with_wakeups(tmp_path / str(enabled), manage=enabled)
        out = tmp_path / str(enabled) / "run"
        result = run(root, {"session-1": [inspect, say("Done.")]}, out)
        assert result["status"] == "completed"
        assert TOOL in offered["session-1"]
        for name in ("list_wakeups", "update_wakeup", "cancel_wakeup"):
            assert (name in offered["session-1"]) is enabled
        reply = next(i["result"] for i in lines(out / "conversation.jsonl") if i["role"] == "tool_result")
        if enabled:
            assert reply == {"status": "ok", "wakeups": []}
        else:
            assert reply["status"] != "ok"


def test_reorder_and_cancel_plans_already_on_the_agenda(tmp_path):
    root = with_wakeups(tmp_path, manage=True, until="2026-11-16T12:00:00-08:00")
    steps = {
        "session-1": [wake(note="A", at="2026-11-16T10:00:00-08:00"),
                      wake(note="B", at="2026-11-15T17:00:00-08:00"), say("OK.")],
        "session-2": [tool("update_wakeup", id="wakeup-1", note="Earlier", in_minutes=30),
                      tool("list_wakeups"), tool("cancel_wakeup", id="wakeup-2"), say("OK.")],
        "wakeup-1": [tool("list_wakeups"), say("Checked.")], "session-3": [say("Done.")],
    }
    out = tmp_path / "run"
    result = run(root, steps, out)
    assert result["status"] == "completed" and not result["faults"]
    assert [s["session"] for s in result["sessions"]] == ["session-1", "session-2", "wakeup-1", "session-3"]
    first, second = result["wakeups"]
    assert first["opens_at"] == "2026-11-15T16:00:00-08:00" and first["note"] == "Earlier"
    assert first["updates"][0]["previous_note"] == "A"
    assert not second["happened"] and second["cancelled_at"] == S2
    a, b = [i["result"]["wakeups"] for i in lines(out / "conversation.jsonl")
            if i["role"] == "tool_result" and i["tool"] == "list_wakeups"]
    assert [x["note"] for x in a] == ["Earlier", "B"] and b == []
    assert not [problem for check in verify(out) for problem in check.problems]


def test_management_is_atomic_and_does_not_refund_the_limit():
    plans = Wakeups.of(WakeupRules(max=1, manage=True), load_task(copy_task()))
    ident = plans.ask({"note": "Keep", "at": S2}, S1, "session-1", 1)["id"]
    for change in ({"at": S1}, {"at": S3, "in_minutes": 1}, {"note": ""}, {"in_minutes": True},
                   {"at": "2026-11-16T12:00:00-08:00"}, {"note": "New", "due": S2}, {}):
        assert plans.manage("update_wakeup", {"id": ident, **change}, S1, 2)["status"] != "ok"
    assert plans.manage("list_wakeups", {}, S1, 3)["wakeups"] == [{"id": ident, "at": S2, "note": "Keep"}]
    assert plans.manage("update_wakeup", {"id": ident, "note": "Changed"}, S1, 4)["at"] == S2
    assert plans.manage("cancel_wakeup", {"id": "session-2"}, S1, 5)["status"] == "not_available"
    assert plans.manage("cancel_wakeup", {"id": ident}, S1, 6)["status"] == "ok"
    assert plans.manage("cancel_wakeup", {"id": ident}, S1, 7)["status"] == "not_available"
    assert plans.ask({"note": "Again", "at": S2}, S1, "session-1", 8)["status"] == "not_available"
    assert not plans.waiting()


def test_manage_survives_lifepack_conversion(tmp_path):
    from pale_runner.lifepack import pack

    root = with_wakeups(tmp_path, manage=True)
    package = tmp_path / "package"
    pack(root, package)
    packed, = (package / "tasks").iterdir()
    assert load_world(packed, load_task(packed)).wakeups == WakeupRules(max=2, manage=True)
