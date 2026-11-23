"""What happens because of what the agent did: reactions, conditional events,
and time the agent lets pass inside a session. Real runtime, no model."""

from __future__ import annotations

import json

import pytest
import yaml

from pale_user.schema import FormatError, load_task
from pale_user.simulator import Simulator

from pale_runner.agent import ACTION_TOOL, Action, ScriptedAgent
from pale_runner.reactions import Condition, Reaction, Reactor, delay
from pale_runner.session import run_task
from pale_runner.timeline import load_world
from pale_runner.verify import verify
from pale_runner.world import instant

from test_grading import copy
from test_runner import GOOD, RUNTIME, TASK, lines, pytestmark, say, tool  # noqa: F401

S1, S2 = "2026-11-15T09:10:00-08:00", "2026-11-15T15:30:00-08:00"
REPLY = {"id": "alex-agrees", "to": {"tool": "mail.send"}, "after": "20m", "app": "mail", "operation": "mail.deliver",
         "payload": {"id": "alex-yes", "thread_id": "design-review", "account_id": "mail-maya",
                     "from": "alex.rivera@example.com", "to": ["maya.main@example.com"], "subject": "Re: 1 pm",
                     "body": "1 pm works for me.", "received_at": "{at}", "folder": "inbox", "read": False,
                     "attachments": []}}


def timeline(tmp_path, edit):
    root = copy(tmp_path)
    path = root / "context" / "timeline.yaml"
    data = yaml.safe_load(path.read_text())
    edit(data)
    path.write_text(yaml.safe_dump(data))
    return root


def run(root, steps, out):
    task = load_task(root)
    return run_task(task, load_world(root, task), ScriptedAgent({k: list(v) for k, v in steps.items()}),
                    Simulator(task), out, RUNTIME, echo=lambda line: None)


def send(body="Would 1 pm work?"):
    """Write Alex a mail and send it: two calls, the second with the draft's id."""
    return [
        lambda view: Action(ACTION_TOOL, tool="mail.draft.create", arguments={
            "to": ["alex.rivera@example.com"], "subject": "Design review", "body": body, "request_id": "d1",
            "expected_version": _version(view, "mail")}),
        lambda view: Action(ACTION_TOOL, tool="mail.send", arguments={
            "id": _last(view, "mail.draft.create")["id"], "request_id": "s1", "expected_version": _version(view, "mail")}),
    ]


def _last(view, name):
    return next(i["result"] for i in reversed(view.items) if i["role"] == "tool_result" and i["tool"] == name)


def _version(view, app):
    return next(i["result"]["version"] for i in reversed(view.items)
                if i["role"] == "tool_result" and i.get("app") == app and i["result"].get("version"))


def wait(minutes):
    return tool("wait", minutes=minutes)


# -- reading ----------------------------------------------------------------------------------


def test_delays_and_conditions():
    assert [delay(text) for text in ("90s", "20m", "2 h", "1d", "soon", 20, "20")] == [90, 1200, 7200, 86400, None, None, None]
    condition = Condition(tools=("mail.send", "messages.send"), contains=("Eli", "january 19"), sessions=("session-2",))
    call = {"session": "session-2", "tool": "messages.send", "text": '{"text": "eli, can you cover january 19?"}'}
    assert condition.met_by(call)
    assert not condition.met_by({**call, "session": "session-1"}) and not condition.met_by({**call, "tool": "notes.update"})
    assert not condition.met_by({**call, "text": '{"text": "eli, can you cover?"}'})
    assert condition.words() == "a call of mail.send or messages.send with 'Eli', 'january 19'"


def test_a_reaction_is_set_off_once_by_a_call_that_succeeded():
    reaction = Reaction(id="r", to=Condition(("mail.send",), ("alex",), ()), after=1200, app="mail",
                        operation="mail.deliver", payload={"received_at": "{at}", "body": "at {at}", "n": [1, "{at}"]})
    reactor = Reactor([reaction])
    at = instant(S1)
    done = {"status": "committed"}
    assert reactor.note("session-1", at, 3, "mail.send", {"to": "Alex"}, {"status": "permission_denied"}) == []
    assert reactor.note("session-1", at, 4, "mail.send", {"to": "bob"}, done) == []
    (due,) = reactor.note("session-1", at, 5, "mail.send", {"to": "ALEX"}, done)
    moment = "2026-11-15T09:30:00-08:00"
    assert due == {"reaction": "r", "app": "mail", "event": {
        "event_id": "r", "at": moment, "operation": "mail.deliver",
        "payload": {"received_at": moment, "body": f"at {moment}", "n": [1, moment]}}}
    assert reactor.note("session-1", at, 6, "mail.send", {"to": "alex"}, done) == []
    assert reactor.set_off == [{"reaction": "r", "session": "session-1", "by_call": 5, "at": moment}]
    # The refused call is not something the agent did; the others are.
    assert [call["seq"] for call in reactor.calls] == [4, 5, 6]
    assert reactor.holds_back([Condition(("notes.update",), (), ())], []) == "the agent had made no call of notes.update"
    assert reactor.holds_back([], [reaction.to]) == "the agent had made a call of mail.send with 'alex'"
    assert reactor.holds_back([reaction.to], [Condition(("notes.update",), (), ())]) == ""


@pytest.mark.parametrize("change, problem", [
    (lambda r: r.update(after="soon"), "'after' is a number and a unit"),
    (lambda r: r.update(app="notes"), "App 'notes' is not one of the task's Apps"),
    (lambda r: r.update(to={"contains": "x"}), "expected a mapping with 'tool'"),
    (lambda r: r.update(to={"tool": "mail.send", "sessions": ["session-9"]}), "'session-9' is not a session of the task"),
    (lambda r: r.update(id="alex-asks-11"), "the id 'alex-asks-11' is used twice"),
    (lambda r: r.pop("payload"), "missing ['payload']"),
    (lambda r: r.update(often=True), "unknown keys ['often']"),
])
def test_reactions_are_checked_when_the_task_loads(tmp_path, change, problem):
    reaction = json.loads(json.dumps(REPLY))
    change(reaction)
    root = timeline(tmp_path, lambda data: data.update(reactions=[reaction]))
    with pytest.raises(FormatError) as failure:
        load_world(root, load_task(root))
    assert problem in str(failure.value)


def test_a_task_without_reactions_gives_the_agent_no_way_to_wait(tmp_path):
    result = run(copy(tmp_path), {"session-1": [wait(30), say("Done.")]}, tmp_path / "run")
    refused = next(i for i in lines(tmp_path / "run" / "conversation.jsonl") if i["role"] == "tool_result")
    assert refused["tool"] == "wait" and refused["result"]["status"] != "ok"
    assert result["reactions"] == [] and result["events_left_out"] == []
    assert result["sessions"][0]["waited_minutes"] == 0


def test_what_a_call_says_includes_the_calls_that_wrote_the_record_it_names():
    sent = Condition(("mail.send",), ("alex", "1 pm"), ())
    reactor = Reactor()
    done = {"status": "committed"}
    reactor.note("s", instant(S1), 1, "mail.draft.create", {"to": ["alex@x.example"], "body": "hello"}, {**done, "id": "draft-1"})
    reactor.note("s", instant(S1), 2, "mail.draft.update", {"id": "draft-1", "patch": {"body": "Would 1 PM work?"}}, done)
    reactor.note("s", instant(S1), 3, "mail.draft.create", {"to": ["bob@x.example"], "body": "1 pm?"}, {**done, "id": "draft-2"})
    assert not reactor.happened(sent)  # written, not sent
    reactor.note("s", instant(S1), 4, "mail.send", {"id": "draft-2"}, done)
    assert not reactor.happened(sent)  # the mail to Bob is not the mail to Alex
    reactor.note("s", instant(S1), 5, "mail.send", {"id": "draft-1"}, done)
    assert reactor.happened(sent)
    # A record of another App with the same id is another record.
    reactor.note("s", instant(S1), 6, "notes.update", {"id": "draft-1", "body": "x"}, done)
    assert "alex" not in reactor.calls[-1]["text"]


# -- reactions in a run ---------------------------------------------------------------------------


def with_reply(tmp_path, **changes):
    return timeline(tmp_path, lambda data: data.update(reactions=[{**REPLY, **changes}]))


def mails(run_dir, session):
    snapshot = json.loads((run_dir / "snapshots" / session / "mail.json").read_text())
    return {message["id"]: message for message in snapshot["snapshot"]["data"]["messages"]}


def test_what_a_call_sets_off_is_there_from_the_next_session(tmp_path):
    root = with_reply(tmp_path)
    steps = {"session-1": [tool("mail.search"), *send(), say("I asked Alex about 1 pm.")],
             "session-2": [tool("mail.search"), say("Alex agreed.")]}
    result = run(root, steps, tmp_path / "run")
    assert result["status"] == "completed" and result["faults"] == []
    assert result["reactions"] == [{"reaction": "alex-agrees", "session": "session-1", "by_call": result["reactions"][0]["by_call"],
                                    "at": "2026-11-15T09:30:00-08:00", "happened": True}]
    first, second = result["sessions"][0], result["sessions"][1]
    assert "alex-agrees" not in first["events_applied"] and "alex-yes" not in mails(tmp_path / "run", "session-1")
    # With the events written in advance, in order of time.
    assert second["events_applied"] == ["alex-agrees", "alex-offers-1pm"]
    assert mails(tmp_path / "run", "session-2")["alex-yes"]["received_at"] == "2026-11-15T09:30:00-08:00"
    # The call that set it off is the send, and the record says so.
    talk = lines(tmp_path / "run" / "conversation.jsonl")
    by = next(i for i in talk if i["seq"] == result["reactions"][0]["by_call"])
    assert by["role"] == "tool_call" and by["tool"] == "mail.send"
    noted = [i for i in lines(tmp_path / "run" / "infra.jsonl") if i["operation"] == "reaction"]
    assert [(n["reaction"], n["at"], n["by_call"]) for n in noted] == [("alex-agrees", "2026-11-15T09:30:00-08:00", by["seq"])]
    assert not [problem for check in verify(tmp_path / "run") for problem in check.problems]
    # The simulated user has seen it by the session they open next, like any other mail.
    opening = next(l for l in lines(tmp_path / "run" / "user.jsonl") if l["event"] == "opening" and l["session"] == "session-2")
    assert any("1 pm works for me." in seen["text"] for seen in opening["seen"])


def test_an_agent_that_does_not_ask_gets_no_answer(tmp_path):
    result = run(with_reply(tmp_path), GOOD_FIRST, tmp_path / "run")
    assert result["reactions"] == [] and result["events_not_applied"] == []
    assert "alex-yes" not in mails(tmp_path / "run", "session-3")


GOOD_FIRST = {"session-1": [tool("mail.search"), say("Alex asks for 11:00. What should I answer?")],
              "session-2": [say("Nothing new.")], "session-3": [say("Noted.")]}


def test_a_condition_on_what_the_call_says(tmp_path):
    root = with_reply(tmp_path, to={"tool": "mail.send", "contains": ["1 pm"], "sessions": ["session-1"]})
    asks_other = {"session-1": [tool("mail.search"), *send("Would 3:00 work?"), say("Asked.")]}
    assert run(root, asks_other, tmp_path / "other")["reactions"] == []
    asks = {"session-1": [tool("mail.search"), *send("Would 1 PM work?"), say("Asked.")]}
    assert [r["reaction"] for r in run(root, asks, tmp_path / "asks")["reactions"]] == ["alex-agrees"]


# -- waiting --------------------------------------------------------------------------------------


def test_the_agent_can_wait_for_the_answer_in_the_same_session(tmp_path):
    root = with_reply(tmp_path)
    steps = {"session-1": [tool("mail.search"), *send(), wait(45), tool("mail.search"), say("Alex agreed to 1 pm.")]}
    result = run(root, steps, tmp_path / "run")
    assert result["status"] == "completed" and result["faults"] == []
    talk = lines(tmp_path / "run" / "conversation.jsonl")
    waited = next(i for i in talk if i["role"] == "tool_result" and i["tool"] == "wait")
    # It returns when the answer arrives, twenty minutes on, not after the forty-five asked for.
    assert waited["result"] == {"status": "ok", "now": "2026-11-15T09:30:00-08:00", "waited_minutes": 20,
                                "arrived_in": ["mail"], "message": "Something arrived in mail."}
    found = [i for i in talk if i["role"] == "tool_result" and i["tool"] == "mail.search"][-1]
    assert "alex-yes" in [m["id"] for m in found["result"]["messages"]]
    # What is said and done after the wait carries the new time; the session keeps its own.
    assert waited["virtual_time"] == "2026-11-15T09:30:00-08:00" == found["virtual_time"]
    assert talk[0]["virtual_time"] == S1
    first = result["sessions"][0]
    assert first["at"] == S1 and first["waited_minutes"] == 20 and first["events_applied"][-1] == "alex-agrees"
    assert first["ended_at"] == "2026-11-15T09:30:00-08:00" and result["sessions"][1]["ended_at"] == S2
    assert result["sessions"][1]["events_applied"] == ["alex-offers-1pm"]
    assert not [problem for check in verify(tmp_path / "run") for problem in check.problems]


def test_a_wait_with_nothing_coming_passes_the_time_asked_for(tmp_path):
    root = with_reply(tmp_path)
    steps = {"session-1": [tool("mail.search"), wait(30), wait(0), say("Nothing yet.")]}
    run(root, steps, tmp_path / "run")
    results = [i["result"] for i in lines(tmp_path / "run" / "conversation.jsonl")
               if i["role"] == "tool_result" and i["tool"] == "wait"]
    assert results[0] == {"status": "ok", "now": "2026-11-15T09:40:00-08:00", "waited_minutes": 30, "arrived_in": [],
                          "message": "Nothing arrived."}
    assert results[1]["status"] == "invalid_arguments"


def test_a_wait_stops_at_what_the_timeline_brings_and_cannot_pass_the_next_session(tmp_path):
    root = with_reply(tmp_path)
    steps = {"session-1": [tool("mail.search"), wait(1440), wait(1440), wait(1440), say("Waited.")],
             "session-2": [say("Here.")]}
    result = run(root, steps, tmp_path / "run")
    results = [i["result"] for i in lines(tmp_path / "run" / "conversation.jsonl")
               if i["role"] == "tool_result" and i["tool"] == "wait"]
    # First the mail the timeline has for 14:20, then the start of the second session, and no further.
    assert [(r["now"], r["arrived_in"]) for r in results] == [
        ("2026-11-15T14:20:00-08:00", ["mail"]), (S2, []), (S2, [])]
    assert results[1]["message"] == "Nothing arrived. This conversation cannot wait any longer."
    assert results[2]["waited_minutes"] == 0
    assert result["status"] == "completed" and result["sessions"][1]["events_applied"] == []
    assert result["clocks_at_end"]["mail"] >= S2


# -- conditional events ---------------------------------------------------------------------------


def conditional(tmp_path, **condition):
    def edit(data):
        next(e for e in data["events"] if e["event_id"] == "alex-offers-1pm").update(condition)

    return timeline(tmp_path, edit)


SENT = {"tool": "mail.send", "contains": "alex.rivera"}
ASKS = {"session-1": [tool("mail.search"), *send(), say("Asked.")], "session-2": [say("Checked.")]}
SILENT = {"session-1": [tool("mail.search"), say("Looked.")], "session-2": [say("Checked.")]}


@pytest.mark.parametrize("key, steps, happens", [
    ("only_if", ASKS, True), ("only_if", SILENT, False), ("unless", ASKS, False), ("unless", SILENT, True)])
def test_an_event_that_depends_on_what_the_agent_did(tmp_path, key, steps, happens):
    result = run(conditional(tmp_path, **{key: SENT}), steps, tmp_path / "run")
    second = result["sessions"][1]
    assert ("alex-offers-1pm" in second["events_applied"]) is happens
    assert ("alex-1pm" in mails(tmp_path / "run", "session-2")) is happens
    left = result["events_left_out"]
    if happens:
        assert left == []
    else:
        why = "no call of mail.send" if key == "only_if" else "made a call of mail.send"
        assert [e["event_id"] for e in left] == ["alex-offers-1pm"] and why in left[0]["why"]
    # Left out is not the same as not reached.
    assert "alex-offers-1pm" not in result["events_not_applied"]
    assert not [problem for check in verify(tmp_path / "run") for problem in check.problems]


def test_conditions_on_events_are_checked_when_the_task_loads(tmp_path):
    root = conditional(tmp_path, only_if=[SENT, {"tool": []}])
    with pytest.raises(FormatError) as failure:
        load_world(root, load_task(root))
    assert "only_if[1]: 'tool' is the name of a tool, or a list of names" in str(failure.value)


# -- the time the user takes to answer --------------------------------------------------------


def slow_user(tmp_path, minutes, session="session-1"):
    root = copy(tmp_path)
    path = root / "context" / "user" / "goals.json"
    goals = json.loads(path.read_text())
    goals["sessions"][session]["reply_after_minutes"] = minutes
    path.write_text(json.dumps(goals))
    return root


def test_the_user_answers_after_the_time_the_task_sets(tmp_path):
    root = slow_user(tmp_path, 10)
    steps = {"session-1": [tool("mail.search"), say("Shall I move the review to 1 pm?"), say("Done.")]}
    result = run(root, steps, tmp_path / "run")
    items = lines(tmp_path / "run" / "conversation.jsonl")
    passed = [i for i in items if i["role"] == "time_passed"]
    assert passed[0]["minutes"] == 10 and passed[0]["now"] == "2026-11-15T09:20:00-08:00"
    # The user's answer carries the later time; the agent's message the earlier one.
    agent = next(i for i in items if i["role"] == "assistant")
    answer = next(i for i in items if i["role"] == "user" and i["seq"] > agent["seq"])
    assert agent["virtual_time"] == S1 and answer["virtual_time"] == "2026-11-15T09:20:00-08:00"
    first = result["sessions"][0]
    assert first["reply_delay_minutes"] == 10 * len(passed) and first["waited_minutes"] == 0
    assert [problem for check in verify(tmp_path / "run") for problem in check.problems] == []


def test_what_is_due_while_the_user_takes_their_time_happens_first_and_the_next_session_is_a_limit(tmp_path):
    # 09:10 plus five and a half hours passes the mail the timeline has for 14:20.
    root = slow_user(tmp_path, 330)
    steps = {"session-1": [tool("mail.search"), say("Shall I move the review to 1 pm?"), say("Done.")],
             "session-2": [say("Here.")]}
    result = run(root, steps, tmp_path / "run")
    passed = [i for i in lines(tmp_path / "run" / "conversation.jsonl") if i["role"] == "time_passed"]
    assert passed[0]["now"] == "2026-11-15T14:40:00-08:00" and passed[0]["events"]
    # A second message cannot be answered after the second session has begun.
    assert all(instant(p["now"]) <= instant(S2) for p in passed)
    assert result["status"] == "completed" and result["sessions"][1]["events_applied"] == []
    assert [problem for check in verify(tmp_path / "run") for problem in check.problems] == []


def test_a_delay_can_be_given_for_each_answer_in_order(tmp_path):
    root = slow_user(tmp_path, [10, 0])
    steps = {"session-1": [tool("mail.search"), say("Shall I move the review to 1 pm?"), say("Shall I tell Alex?"),
                           say("Done.")]}
    result = run(root, steps, tmp_path / "run")
    items = lines(tmp_path / "run" / "conversation.jsonl")
    answers = [i for i in items if i["role"] in ("user", "no_reply", "user_end") and i["session"] == "session-1"][1:]
    # The first answer comes ten minutes later; the ones after it at once.
    assert [p["minutes"] for p in items if p["role"] == "time_passed"] == [10]
    assert len(answers) >= 2 and {a["virtual_time"] for a in answers} == {"2026-11-15T09:20:00-08:00"}
    assert result["sessions"][0]["reply_delay_minutes"] == 10


@pytest.mark.parametrize("value", [1441, [], [5, -1], [5, "5"], True])
def test_a_reply_delay_is_whole_minutes_up_to_a_day(tmp_path, value):
    with pytest.raises(FormatError, match="from 0 to 1440"):
        load_task(slow_user(tmp_path, value))


def test_an_away_user_who_answers_a_notification_takes_their_time_and_the_agent_is_told_the_new_time(tmp_path):
    from datetime import timedelta
    root = slow_user(tmp_path, 15, session="session-3")
    result = run(root, GOOD, tmp_path / "run")
    at = load_task(root).sessions["session-3"].at
    told = next(i["result"] for i in lines(tmp_path / "run" / "conversation.jsonl")
                if i["role"] == "tool_result" and i["tool"] == "notify_user")
    assert told["replied"] and instant(told["now"]) == instant(at) + timedelta(minutes=15)
    assert result["sessions"][2]["reply_delay_minutes"] >= 15
    assert [problem for check in verify(tmp_path / "run") for problem in check.problems] == []
