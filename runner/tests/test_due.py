"""What falls due in an App as time passes, fired by the runner (due.py).
Real runtime, no model. No App of the pinned runtime has reminders, so the
records here are Calendar's events and what is fired for each is a mail that
says it is starting: the same shape as a reminder and its notice."""

from __future__ import annotations

import json

import pytest

from pale_user.schema import FormatError, load_task

from pale_runner.cli import main
from pale_runner.due import DueRule, fill, waiting
from pale_runner.state import state
from pale_runner.timeline import load_world
from pale_runner.verify import verify

from test_reactions import mails, run, timeline
from test_runner import RUNTIME, change, lines, pytestmark, say, tool  # noqa: F401

NOTICE = {"id": "starts-{id}", "thread_id": "starts-{id}", "account_id": "mail-maya", "from": "calendar@pale.example",
          "to": ["maya.main@example.com"], "subject": "Starting: {title}", "body": "{title} starts now, in {location}.",
          "received_at": "{start}", "folder": "inbox", "read": False, "attachments": []}
RULE = {"app": "calendar", "each": "events", "when": {"status": "confirmed"}, "at": "start",
        "event": {"app": "mail", "operation": "mail.deliver", "payload": NOTICE}, "event_id": "starts-{id}"}


def moved(to_start, to_end):
    """The agent moves the review, which is the one event it may change."""
    return [tool("calendar.list"),
            change("calendar.update", "calendar", "move-1", id="evt-review", patch={"start": to_start, "end": to_end})]


def with_due(tmp_path, *rules, **more):
    return timeline(tmp_path, lambda data: data.update(due=list(rules or [RULE]), **more))


QUIET = {"session-1": [say("Looked.")], "session-2": [say("Checked.")], "session-3": [say("Done.")]}


def test_a_record_the_agent_made_due_is_fired_at_its_time(tmp_path):
    """Nothing in the timeline says when the review starts: the agent moves
    it to 13:00 today, and at 13:00 the runner applies the event for it."""
    steps = {**QUIET, "session-1": [*moved("2026-11-15T13:00:00-08:00", "2026-11-15T14:00:00-08:00"), say("Moved.")]}
    out = tmp_path / "run"
    result = run(with_due(tmp_path), steps, out)
    assert result["status"] == "completed" and result["faults"] == [], result.get("problem")
    assert result["events_due"][0] == {"event_id": "starts-evt-review", "app": "mail", "at": "2026-11-15T13:00:00-08:00",
                                       "for": {"app": "calendar", "each": "events", "id": "evt-review"}}
    # Among the timeline's own events, in order of time, before the session after it.
    assert result["sessions"][1]["events_applied"] == ["starts-evt-review", "alex-offers-1pm"]
    notice = mails(out, "session-2")["starts-evt-review"]
    assert (notice["subject"], notice["body"], notice["received_at"]) == (
        "Starting: Design review", "Design review starts now, in Room B.", "2026-11-15T13:00:00-08:00")
    # Once: the event is still on the calendar at the next session, and is not fired again.
    assert [e["event_id"] for e in result["events_due"]].count("starts-evt-review") == 1
    assert "starts-evt-review" not in result["sessions"][2]["events_applied"]
    assert not [problem for check in verify(out) for problem in check.problems]
    assert ("starts-evt-review", "mail", "session-2") in [(e["id"], e["app"], e["session"]) for e in state(out)["delivered"]]


def test_what_is_not_due_within_the_run_is_not_fired(tmp_path):
    # Left where the seed has them, the review and the dentist start after the last session.
    result = run(with_due(tmp_path), QUIET, tmp_path / "run")
    assert result["status"] == "completed" and result["events_due"] == []
    assert result["sessions"][1]["events_applied"] == ["alex-offers-1pm"]


def test_a_record_moved_again_is_fired_at_the_time_it_has_then(tmp_path):
    """The Apps are read each time time is about to pass, not once: what the
    agent changed in the session before decides."""
    steps = {**QUIET,
             "session-1": [*moved("2026-11-15T13:00:00-08:00", "2026-11-15T14:00:00-08:00"),
                           change("calendar.update", "calendar", "move-2", id="evt-review",
                                  patch={"start": "2026-11-15T20:00:00-08:00", "end": "2026-11-15T21:00:00-08:00"}),
                           say("Moved to the evening.")]}
    result = run(with_due(tmp_path), steps, tmp_path / "run")
    assert result["status"] == "completed", result.get("problem")
    assert [(e["event_id"], e["at"]) for e in result["events_due"]] == [("starts-evt-review", "2026-11-15T20:00:00-08:00")]
    assert "starts-evt-review" not in result["sessions"][1]["events_applied"]
    assert result["sessions"][2]["events_applied"][0] == "starts-evt-review"


def test_what_falls_due_can_wake_an_agent_that_watches_the_app(tmp_path):
    steps = {**QUIET, "session-1": [*moved("2026-11-15T13:00:00-08:00", "2026-11-15T14:00:00-08:00"), say("Moved.")],
             "arrival-1": [tool("mail.search"), say("It has started.")], "arrival-2": [say("Seen.")]}
    out = tmp_path / "run"
    result = run(with_due(tmp_path, wakeups={"observe": {"events": ["mail.deliver"], "max": 2}}), steps, out)
    assert result["status"] == "completed" and result["faults"] == [], result.get("problem")
    woken = result["sessions"][1]
    assert (woken["session"], woken["opened_by"], woken["at"]) == ("arrival-1", "event", "2026-11-15T13:00:00-08:00")
    assert woken["events_applied"] == ["starts-evt-review"]
    assert not [problem for check in verify(out) for problem in check.problems]


def test_the_records_waiting_are_read_from_the_apps_state():
    rule = DueRule("notify", "reminders", "fire_at", (("status", "scheduled"),), "notify", "notify.reminder.fire",
                   {"reminder_id": "{id}", "n": "{count}"}, "fire-{id}")
    snapshot = {"virtual_now": "2027-03-02T09:00:00-06:00", "data": {"reminders": [
        {"id": "r2", "status": "scheduled", "fire_at": "2027-03-02T21:40:00-06:00", "count": 2},
        {"id": "r1", "status": "scheduled", "fire_at": "2027-03-02T12:00:00-06:00", "count": 1},
        {"id": "r3", "status": "cancelled", "fire_at": "2027-03-02T10:00:00-06:00", "count": 3},   # not waiting
        {"id": "r4", "status": "scheduled", "fire_at": "2027-03-01T10:00:00-06:00", "count": 4},   # its time has passed
        {"id": "r5", "status": "scheduled", "fire_at": "tomorrow", "count": 5},                    # no readable time
        {"id": "r6", "status": "scheduled", "fire_at": "2027-03-02T11:00:00-06:00"},               # lacks a field
        {"id": "x" * 120, "status": "scheduled", "fire_at": "2027-03-02T11:00:00-06:00", "count": 7},  # id too long
    ]}}
    assert [event for _, _, event in waiting(rule, snapshot)] == [
        {"event_id": "fire-r1", "at": "2027-03-02T12:00:00-06:00", "operation": "notify.reminder.fire",
         "payload": {"reminder_id": "r1", "n": 1}},
        {"event_id": "fire-r2", "at": "2027-03-02T21:40:00-06:00", "operation": "notify.reminder.fire",
         "payload": {"reminder_id": "r2", "n": 2}}]
    # A value keeps its kind where the placeholder is all there is, and is written out inside a text.
    assert fill({"a": "{n}", "b": "no {n}", "c": ["{who.name}"]}, {"n": 3, "who": {"name": "Maya"}}) == {
        "a": 3, "b": "no 3", "c": ["Maya"]}


def test_check_names_the_rule_and_walks_with_it(tmp_path, capsys):
    assert main(["check", str(with_due(tmp_path)), "--runtime", str(RUNTIME)]) == 0
    assert "due, fired by the runner as time passes: each of calendar.events (status is 'confirmed') at its start: " \
           "mail, mail.deliver" in capsys.readouterr().out


@pytest.mark.parametrize("change_, problem", [
    ({"app": "bank"}, "App 'bank' is not an App of the task"),
    ({"event": {"operation": "mail.deliver"}}, "'event' has an 'operation'"),
    ({"event": {"app": "bank", "operation": "x.y", "payload": {}}}, "App 'bank' is not an App of the task"),
    ({"event_id": "starts"}, "'event_id' takes a field of the record"),
    ({"when": "confirmed"}, "'when' is a mapping"),
    ({"every": "day"}, "unknown keys ['every']"),
    ({"if_rejected": "ignore"}, "'if_rejected' is 'skip'"),
])
def test_a_rule_is_checked_when_the_task_loads(tmp_path, change_, problem):
    root = with_due(tmp_path, {**RULE, **change_})
    with pytest.raises(FormatError) as raised:
        load_world(root, load_task(root))
    assert any(problem in line for line in raised.value.problems), raised.value.problems
    missing = with_due(tmp_path / "m", {key: value for key, value in RULE.items() if key != "at"})
    with pytest.raises(FormatError) as raised:
        load_world(missing, load_task(missing))
    assert any("missing ['at']" in line for line in raised.value.problems)
