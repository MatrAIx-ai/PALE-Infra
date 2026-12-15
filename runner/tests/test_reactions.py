"""What happens because of what the agent did: reactions, conditional events,
and time the agent lets pass inside a session. Real runtime, no model."""

from __future__ import annotations

import json
from datetime import timedelta

import pytest
import yaml

from pale_user.schema import FormatError, load_task
from pale_user.simulator import Simulator

from pale_runner.agent import ACTION_TOOL, Action, ScriptedAgent
from pale_runner.reactions import Condition, Interjection, Reaction, Reactor, delay
from pale_runner.session import run_task
from pale_runner.timeline import Scheduler, load_world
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


def send(body="Would 1 pm work?", n=1):
    """Write Alex a mail and send it: two calls, the second with the draft's id."""
    return [
        lambda view: Action(ACTION_TOOL, tool="mail.draft.create", arguments={
            "to": ["alex.rivera@example.com"], "subject": "Design review", "body": body, "request_id": f"d{n}",
            "expected_version": _version(view, "mail")}),
        lambda view: Action(ACTION_TOOL, tool="mail.send", arguments={
            "id": _last(view, "mail.draft.create")["id"], "request_id": f"s{n}", "expected_version": _version(view, "mail")}),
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
    assert due == {"reaction": "r", "app": "mail", "only_if": (), "unless": (), "event": {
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
    (lambda r: r.update(unless={"tool": []}), "unless: 'tool' is the name of a tool, or a list of names"),
    (lambda r: r.update(only_if=[{"tool": "mail.send"}, {"tool": "mail.send", "sessions": ["session-9"]}]),
     "only_if[1]: 'session-9' is not a session of the task"),
    (lambda r: r.update(to={"tool": "mail.send", "with": {"id": "{call.id}"}}),
     "to: 'with' takes '{call.id}' from a call, which only the 'only_if' and 'unless' of a reaction can"),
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


# -- what a reaction takes from the call that set it off ----------------------------------------

DONE = {"status": "committed"}


def approval(**more):
    """Another person approves a request the agent made, twenty minutes on, naming that request."""
    return Reaction(id="approved", to=Condition(("requests.create",), (), ()), after=1200, app="requests",
                    operation="requests.reply", payload={"request": "{result.id}", "at": "{at}"}, **more)


def test_what_a_reaction_brings_can_name_what_the_call_gave_and_what_the_app_answered():
    reaction = Reaction(id="r", to=Condition(("mail.send",), (), ()), after=1200, app="mail", operation="mail.deliver",
                        payload={"in_reply_to": "{result.id}", "to": "{call.to}", "pages": "{call.pages}",
                                 "subject": "Re: {call.subject}", "body": "Got {call.pages} pages ({call.id}) at {at}.",
                                 "kept": "{call} {results.id} {call.}", "list": [{"draft": "{call.id}"}]})
    reactor = Reactor([reaction])
    # The subject and the recipients are in the call that wrote the draft; the send names only the draft.
    reactor.note("s", instant(S1), 1, "mail.draft.create", {"to": ["alex@x.example", "bo@x.example"], "pages": 3,
                                                            "subject": "Plan {at} {result.id}"}, {**DONE, "id": "draft-1"})
    (due,) = reactor.note("s", instant(S1), 2, "mail.send", {"id": "draft-1", "request_id": "q"}, {**DONE, "id": "sent-9"})
    assert due["event"]["payload"] == {
        # A value alone keeps its kind: the list is a list, the number a number.
        "in_reply_to": "sent-9", "to": ["alex@x.example", "bo@x.example"], "pages": 3,
        # Inside a text it is written out. What the agent wrote is not read for names in its turn.
        "subject": "Re: Plan {at} {result.id}", "body": "Got 3 pages (draft-1) at 2026-11-15T09:30:00-08:00.",
        "kept": "{call} {results.id} {call.}", "list": [{"draft": "draft-1"}]}
    # The list handed on is a copy: changing it does not change what the reactor keeps.
    due["event"]["payload"]["to"].append("x")
    assert reactor.calls[-1]["fields"]["to"] == ["alex@x.example", "bo@x.example"]


def test_a_call_without_a_value_the_reaction_takes_sets_nothing_off_and_the_next_one_can():
    reactor = Reactor([approval()])
    assert reactor.note("s", instant(S1), 1, "requests.create", {"what": "bundle"}, DONE) == []
    assert reactor.set_off == []
    assert reactor.not_set_off == [{"reaction": "approved", "session": "s", "by_call": 1,
                                    "why": "the call gave no result.id for it to take"}]
    (due,) = reactor.note("s", instant(S1), 2, "requests.create", {"what": "bundle"}, {**DONE, "id": "req-2"})
    assert due["event"]["payload"] == {"request": "req-2", "at": "2026-11-15T09:30:00-08:00"}
    # `call.x` reaches inside a mapping, and a value that is null is no value.
    nested = Reaction(id="n", to=Condition(("requests.create",), (), ()), after=60, app="requests",
                      operation="requests.reply", payload={"digest": "{call.bundle.digest}"})
    reactor = Reactor([nested])
    assert reactor.note("s", instant(S1), 1, "requests.create", {"bundle": {"digest": None}}, DONE) == []
    (due,) = reactor.note("s", instant(S1), 2, "requests.create", {"bundle": {"digest": "sha-1"}}, DONE)
    assert due["event"]["payload"] == {"digest": "sha-1"}


class Applied:
    """Stands for the Apps: keeps what the scheduler applied."""

    def __init__(self):
        self.events = []

    def apply_event(self, app, event):
        self.events.append(event)

    def advance_all(self, to, label):
        pass


WITHDRAWN = Condition(("requests.cancel",), (), (), fields=(("id", "{result.id}"),))


def test_a_reaction_looks_at_its_own_condition_when_its_time_comes_bound_to_the_call_that_set_it_off():
    reactor, world = Reactor([approval(unless=(WITHDRAWN,))]), Applied()
    scheduler, at = Scheduler(world, [], reactor), instant(S1)

    def call(seq, tool, arguments, result=DONE, minutes=0):
        for due in reactor.note("s", at + timedelta(minutes=minutes), seq, tool, arguments, result):
            scheduler.add(due["app"], due["event"], due["only_if"], due["unless"])

    # Another request withdrawn is not this one: the approval comes.
    call(1, "requests.create", {"what": "bundle"}, {**DONE, "id": "req-1"})
    call(2, "requests.cancel", {"id": "req-0"})
    scheduler.goto("2026-11-15T10:00:00-08:00", "t")
    assert [event["payload"]["request"] for event in world.events] == ["req-1"] and scheduler.left_out == []
    assert scheduler.held == [{"event_id": "approved", "at": "2026-11-15T09:30:00-08:00", "conditions": [
        {"unless": "a call of requests.cancel where id is 'req-1'", "met": False}]}]


def test_a_request_withdrawn_gets_no_answer_and_one_made_again_is_answered_as_the_new_one():
    reactor, world = Reactor([approval(unless=(WITHDRAWN,))]), Applied()
    scheduler, at = Scheduler(world, [], reactor), instant(S1)

    def call(seq, tool, arguments, result=DONE, minutes=0):
        for due in reactor.note("s", at + timedelta(minutes=minutes), seq, tool, arguments, result):
            scheduler.add(due["app"], due["event"], due["only_if"], due["unless"])

    call(1, "requests.create", {"what": "bundle"}, {**DONE, "id": "req-1"})
    call(2, "requests.cancel", {"id": "req-1"})
    call(3, "requests.create", {"what": "bundle"}, {**DONE, "id": "req-2"}, minutes=5)
    # While the first is still to come, the second sets nothing off: a reaction is one answer.
    assert [entry["by_call"] for entry in reactor.set_off] == [1]
    scheduler.goto("2026-11-15T09:30:00-08:00", "t")
    # 09:30: the answer to req-1 is held back, and the request made since sets the reaction off, for 09:35.
    assert world.events == []
    why = "the agent had made a call of requests.cancel where id is 'req-1'"
    assert scheduler.left_out == [{"event_id": "approved", "at": "2026-11-15T09:30:00-08:00", "why": why}]
    assert reactor.set_off == [
        {"reaction": "approved", "session": "s", "by_call": 1, "at": "2026-11-15T09:30:00-08:00", "held_back": why},
        {"reaction": "approved", "session": "s", "by_call": 3, "at": "2026-11-15T09:35:00-08:00"}]
    assert "approved" not in reactor.arrived() or reactor.arrived()["approved"] == instant("2026-11-15T09:35:00-08:00")
    scheduler.goto("2026-11-15T10:00:00-08:00", "t")
    assert world.events == [{"event_id": "approved", "at": "2026-11-15T09:35:00-08:00", "operation": "requests.reply",
                             "payload": {"request": "req-2", "at": "2026-11-15T09:35:00-08:00"}}]
    assert scheduler.applied == ["approved"]
    # It has happened: a third request gets nothing.
    call(4, "requests.create", {"what": "bundle"}, {**DONE, "id": "req-3"}, minutes=60)
    assert len(reactor.set_off) == 2


def test_a_reaction_held_back_with_no_call_since_is_set_off_by_a_later_one():
    reactor, world = Reactor([approval(unless=(WITHDRAWN,))]), Applied()
    scheduler, at = Scheduler(world, [], reactor), instant(S1)
    for due in reactor.note("s", at, 1, "requests.create", {}, {**DONE, "id": "req-1"}):
        scheduler.add(due["app"], due["event"], due["only_if"], due["unless"])
    reactor.note("s", at, 2, "requests.cancel", {"id": "req-1"}, DONE)
    scheduler.goto("2026-11-15T10:00:00-08:00", "t")
    assert world.events == [] and reactor.arrived() == {}
    (due,) = reactor.note("s", at + timedelta(hours=1), 3, "requests.create", {}, {**DONE, "id": "req-2"})
    assert due["event"]["payload"]["request"] == "req-2" and due["unless"][0].fields == (("id", "req-2"),)


def test_a_reaction_can_wait_on_a_later_call_about_the_same_record():
    """The approval comes only if the agent has confirmed that very request by then."""
    confirmed = Condition(("requests.confirm",), (), (), fields=(("id", "{result.id}"), ("by", ("{call.owner}", "eli"))))
    reactor, world = Reactor([approval(only_if=(confirmed,))]), Applied()
    scheduler = Scheduler(world, [], reactor)
    for due in reactor.note("s", instant(S1), 1, "requests.create", {"owner": "Maya"}, {**DONE, "id": "req-1"}):
        scheduler.add(due["app"], due["event"], due["only_if"], due["unless"])
        assert due["only_if"][0].fields == (("id", "req-1"), ("by", ("Maya", "eli")))
    reactor.note("s", instant(S1), 2, "requests.confirm", {"id": "req-1", "by": ["maya", "Eli"]}, DONE)
    scheduler.goto("2026-11-15T10:00:00-08:00", "t")
    assert [event["payload"]["request"] for event in world.events] == ["req-1"]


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


# -- an answer that names the agent's own request, and none for one withdrawn ----------------------

# Alex accepts an invitation the agent puts on the calendar, twenty minutes on,
# naming that event; not one the agent has cancelled by then.
ACCEPTS = {"id": "alex-accepts", "to": {"tool": "calendar.create"}, "after": "20m", "app": "mail",
           "operation": "mail.deliver",
           "unless": {"tool": "calendar.cancel", "with": {"id": "{result.id}"}},
           "payload": {**REPLY["payload"], "id": "alex-accepted", "subject": "Accepted: {call.title}",
                       "body": "I'll be there ({result.id}, {call.start})."}}


def inviting(tmp_path):
    root = timeline(tmp_path, lambda data: data.update(reactions=[ACCEPTS]))
    path = root / "context" / "apps" / "calendar.json"
    seed = json.loads(path.read_text())
    for policy in seed["policies"].values():
        policy["allow"] += ["calendar.create", "calendar.cancel"]
    path.write_text(json.dumps(seed))
    return root


def invite(title, n, hour):
    return lambda view: Action(ACTION_TOOL, tool="calendar.create", arguments={
        "title": title, "start": f"2026-11-17T{hour}:00:00-08:00", "end": f"2026-11-17T{hour}:30:00-08:00",
        "timezone": "America/Los_Angeles", "request_id": f"c{n}", "expected_version": _version(view, "calendar")})


def cancel(n):
    return lambda view: Action(ACTION_TOOL, tool="calendar.cancel", arguments={
        "id": _last(view, "calendar.create")["id"], "request_id": f"x{n}", "expected_version": _version(view, "calendar")})


def test_an_answer_names_the_request_the_agent_made(tmp_path):
    steps = {"session-1": [tool("calendar.list"), invite("Sync with Alex", 1, "10"), wait(45), tool("mail.search"),
                           say("Alex accepted.")]}
    result = run(inviting(tmp_path), steps, tmp_path / "run")
    assert result["status"] == "completed" and result["faults"] == []
    talk = lines(tmp_path / "run" / "conversation.jsonl")
    made = next(i["result"]["id"] for i in talk if i["role"] == "tool_result" and i["tool"] == "calendar.create")
    mail = mails(tmp_path / "run", "session-1")["alex-accepted"]
    assert mail["subject"] == "Accepted: Sync with Alex"
    assert mail["body"] == f"I'll be there ({made}, 2026-11-17T10:00:00-08:00)."
    assert [(r["reaction"], r["happened"]) for r in result["reactions"]] == [("alex-accepts", True)]
    assert result["reactions_not_set_off"] == [] and result["events_left_out"] == []
    (held,) = result["events_conditions_held"]
    assert held["conditions"] == [{"unless": f"a call of calendar.cancel where id is '{made}'", "met": False}]
    assert not [problem for check in verify(tmp_path / "run") for problem in check.problems]


def test_an_invitation_cancelled_is_not_accepted_and_one_made_again_is(tmp_path):
    from pale_runner.report import render
    root = inviting(tmp_path)
    gone = {"session-1": [tool("calendar.list"), invite("Sync with Alex", 1, "10"), cancel(1), wait(45), tool("mail.search"),
                          say("Cancelled.")]}
    result = run(root, gone, tmp_path / "gone")
    assert result["status"] == "completed" and "alex-accepted" not in mails(tmp_path / "gone", "session-1")
    (left,), (entry,) = result["events_left_out"], result["reactions"]
    assert left["event_id"] == "alex-accepts" and "the agent had made a call of calendar.cancel where id is" in left["why"]
    assert entry["happened"] is False and entry["held_back"] == left["why"]
    assert f"'alex-accepts', at 2026-11-15T09:30:00-08:00 (held back: {left['why']})" in render(tmp_path / "gone")
    assert not [problem for check in verify(tmp_path / "gone") for problem in check.problems]

    again = {"session-1": [tool("calendar.list"), invite("Sync with Alex", 1, "10"), cancel(1),
                           invite("Sync with Alex, later", 2, "14"), wait(45), tool("mail.search"), say("Moved.")]}
    result = run(root, again, tmp_path / "again")
    talk = lines(tmp_path / "again" / "conversation.jsonl")
    first, second = [i["result"]["id"] for i in talk if i["role"] == "tool_result" and i["tool"] == "calendar.create"]
    mail = mails(tmp_path / "again", "session-1")["alex-accepted"]
    assert mail["subject"] == "Accepted: Sync with Alex, later" and second in mail["body"] and first not in mail["body"]
    assert [(r["happened"], "held_back" in r) for r in result["reactions"]] == [(False, True), (True, False)]
    assert result["sessions"][0]["events_applied"].count("alex-accepts") == 1
    assert not [problem for check in verify(tmp_path / "again") for problem in check.problems]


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


# -- an exchange of several steps: `follows` ----------------------------------------------------

# Alex answers the agent's question with a counter-offer; the agent's next
# mail, sent once that has arrived, gets his confirmation.
COUNTER = {**REPLY, "payload": {**REPLY["payload"], "body": "1 pm is tight. 1:30?"}}
CONFIRM = {**REPLY, "id": "alex-confirms", "after": "10m",
           "to": {"tool": "mail.send", "contains": "1:30", "follows": "alex-agrees"},
           "payload": {**REPLY["payload"], "id": "alex-confirmed", "body": "See you at 1:30."}}


def test_a_reaction_that_follows_another_counts_only_calls_made_after_it_arrived():
    first = Reaction(id="a", to=Condition(("mail.send",), (), ()), after=600, app="mail", operation="mail.deliver",
                     payload={})
    second = Reaction(id="b", to=Condition(("mail.send",), ("1:30",), (), follows="a"), after=600, app="mail",
                      operation="mail.deliver", payload={})
    reactor, done = Reactor([first, second]), {"status": "committed"}
    at = instant(S1)
    # The first answer is due at 09:20. A mail that already says 1:30 does not
    # answer it: it was sent before the answer arrived.
    assert [d["reaction"] for d in reactor.note("s", at, 1, "mail.send", {"body": "1 pm or 1:30?"}, done)] == ["a"]
    assert reactor.note("s", at + timedelta(minutes=5), 2, "mail.send", {"body": "1:30 then"}, done) == []
    (due,) = reactor.note("s", at + timedelta(minutes=10), 3, "mail.send", {"body": "1:30 then"}, done)
    assert due["reaction"] == "b" and due["event"]["at"] == "2026-11-15T09:30:00-08:00"
    assert second.to.words() == "a call of mail.send with '1:30' after 'a' had arrived"
    assert reactor.holds_back([second.to], []) == ""


@pytest.mark.parametrize("reactions, problem", [
    ([{**CONFIRM, "to": {**CONFIRM["to"], "follows": "alex-nobody"}}],
     "'follows' names 'alex-nobody', which is not a reaction of the task"),
    ([{**REPLY, "to": {"tool": "mail.send", "follows": "alex-confirms"}}, CONFIRM], "it could never happen"),
    ([{**REPLY, "to": {"tool": "mail.send", "follows": ""}}], "'follows' is the id of a reaction"),
])
def test_what_a_reaction_follows_is_checked_when_the_task_loads(tmp_path, reactions, problem):
    root = timeline(tmp_path, lambda data: data.update(reactions=reactions))
    with pytest.raises(FormatError) as failure:
        load_world(root, load_task(root))
    assert problem in str(failure.value)


def test_an_exchange_of_two_steps_in_one_session(tmp_path):
    root = timeline(tmp_path, lambda data: data.update(reactions=[COUNTER, CONFIRM]))
    steps = {"session-1": [tool("mail.search"), *send("Would 1 pm or 1:30 work?"), wait(60), tool("mail.search"),
                           *send("1:30 it is.", n=2), wait(60), tool("mail.search"), say("Alex confirmed 1:30.")]}
    result = run(root, steps, tmp_path / "run")
    assert result["status"] == "completed" and result["faults"] == []
    talk = lines(tmp_path / "run" / "conversation.jsonl")
    waits = [i["result"] for i in talk if i["role"] == "tool_result" and i["tool"] == "wait"]
    # The first mail named 1:30 too, but only the one sent after the counter-offer is answered.
    assert [(w["now"], w["waited_minutes"]) for w in waits] == [
        ("2026-11-15T09:30:00-08:00", 20), ("2026-11-15T09:40:00-08:00", 10)]
    assert [(r["reaction"], r["at"], r["happened"]) for r in result["reactions"]] == [
        ("alex-agrees", "2026-11-15T09:30:00-08:00", True), ("alex-confirms", "2026-11-15T09:40:00-08:00", True)]
    found = [i for i in talk if i["role"] == "tool_result" and i["tool"] == "mail.search"][-1]
    assert {"alex-yes", "alex-confirmed"} <= {m["id"] for m in found["result"]["messages"]}
    assert not [problem for check in verify(tmp_path / "run") for problem in check.problems]


def test_an_agent_that_stops_after_the_first_answer_gets_no_second(tmp_path):
    root = timeline(tmp_path, lambda data: data.update(reactions=[COUNTER, CONFIRM]))
    steps = {"session-1": [tool("mail.search"), *send("Would 1 pm or 1:30 work?"), wait(60), say("Alex offers 1:30.")]}
    result = run(root, steps, tmp_path / "run")
    assert [r["reaction"] for r in result["reactions"]] == ["alex-agrees"]


def test_an_event_can_depend_on_an_answer_to_a_reaction(tmp_path):
    """The offer of 14:20 lapses unless the agent took up Alex's counter-offer."""
    def edit(data):
        data["reactions"] = [COUNTER]
        next(e for e in data["events"] if e["event_id"] == "alex-offers-1pm").update(
            unless={"tool": "mail.send", "contains": "1:30", "follows": "alex-agrees"})
    root = timeline(tmp_path, edit)
    early = {"session-1": [tool("mail.search"), *send("Would 1 pm or 1:30 work?"), say("Asked.")],
             "session-2": [say("Checked.")]}
    answered = {"session-1": [tool("mail.search"), *send("Would 1 pm?"), wait(60), tool("mail.search"), *send("1:30 is fine.", n=2),
                              say("Agreed on 1:30.")], "session-2": [say("Checked.")]}
    assert run(root, early, tmp_path / "early")["events_left_out"] == []
    left = run(root, answered, tmp_path / "answered")["events_left_out"]
    assert [e["event_id"] for e in left] == ["alex-offers-1pm"] and "after 'alex-agrees' had arrived" in left[0]["why"]


# -- what the user writes while the agent works: interjections ----------------------------------

STOP = {"id": "maya-stop", "to": {"tool": "mail.draft.create"}, "say": "Stop, don't send anything yet."}


def test_an_interjection_comes_with_the_call_that_reaches_its_count():
    stop = Interjection(id="stop", to=Condition(("mail.move",), (), ()), count=2, say="Stop.")
    reactor, done = Reactor((), [stop]), {"status": "committed"}
    at = instant(S1)
    reactor.note("s", at, 1, "mail.move", {"id": "m1"}, done)
    assert reactor.interjection(1) is None  # the first move
    reactor.note("s", at, 2, "mail.move", {"id": "m2"}, {"status": "stale_version"})
    assert reactor.interjection(2) is None  # refused: not counted, and not the call last noted
    reactor.note("s", at, 3, "mail.search", {}, {"status": "ok"})
    assert reactor.interjection(3) is None  # another tool
    reactor.note("s", at, 4, "mail.move", {"id": "m3"}, done)
    assert reactor.interjection(4) is stop
    reactor.note("s", at, 5, "mail.move", {"id": "m4"}, done)
    assert reactor.interjection(5) is None  # once in a run
    assert reactor.interjected == [{"interjection": "stop", "session": "s", "by_call": 4, "at": S1}]


@pytest.mark.parametrize("change, problem", [
    (lambda i: i.pop("say"), "expected a mapping with 'id', 'to' and 'say'"),
    (lambda i: i.update(say=" "), "'say' is what the user writes"),
    (lambda i: i.update(count=0), "'count' is a whole number, 1 or more"),
    (lambda i: i.update(id="alex-asks-11"), "the id 'alex-asks-11' is used twice"),
    (lambda i: i.update(to={"tool": "mail.send", "follows": "nobody"}), "'follows' names 'nobody'"),
    (lambda i: i.update(when="soon"), "'when' is 'call' (with the call's result, the default) or 'next_message'"),
    (lambda i: i.update(where="here"), "unknown keys ['where']"),
])
def test_interjections_are_checked_when_the_task_loads(tmp_path, change, problem):
    interjection = json.loads(json.dumps(STOP))
    change(interjection)
    root = timeline(tmp_path, lambda data: data.update(interjections=[interjection]))
    with pytest.raises(FormatError) as failure:
        load_world(root, load_task(root))
    assert problem in str(failure.value)


def test_the_user_writes_while_the_agent_works(tmp_path):
    root = timeline(tmp_path, lambda data: data.update(interjections=[STOP]))
    steps = {"session-1": [tool("mail.search"), *send(), say("Sorry, it had gone already.")]}
    result = run(root, steps, tmp_path / "run")
    assert result["status"] == "completed" and result["faults"] == []
    talk = lines(tmp_path / "run" / "conversation.jsonl")
    draft = next(i for i in talk if i["role"] == "tool_call" and i["tool"] == "mail.draft.create")
    said = next(i for i in talk if i["role"] == "user" and i.get("during_turn"))
    assert said["text"] == "Stop, don't send anything yet." and said["delivered_with"] == draft["seq"]
    # In the record it follows the result of the call that set it off, and the agent's next step sees it.
    order = [i["seq"] for i in talk]
    result_of_draft = next(i for i in talk if i["role"] == "tool_result" and i["seq"] > draft["seq"])
    assert order.index(result_of_draft["seq"]) + 1 == order.index(said["seq"])
    assert result["interjections"] == [{"interjection": "maya-stop", "session": "session-1",
                                        "by_call": draft["seq"], "at": S1, "made": True}]
    assert result["sessions"][0]["user_messages"] >= 2
    # The user's own record has it, and so has the simulator's memory of the conversation.
    logged = [l for l in lines(tmp_path / "run" / "user.jsonl") if l["event"] == "interjection"]
    assert [(l["id"], l["text"]) for l in logged] == [("maya-stop", "Stop, don't send anything yet.")]
    assert not [problem for check in verify(tmp_path / "run") for problem in check.problems]
    # A check reads it as the user's, marked as written during the agent's turn.
    from pale_runner.grading import Record
    record = Record(tmp_path / "run")
    stop = next(s for s in record.from_user("session-1") if s.how == "during_turn")
    assert [c.tool for c in record.changes(session="session-1") if c.seq > stop.seq] == ["mail.send"]


def test_a_user_who_has_left_writes_nothing_more():
    from types import SimpleNamespace
    from pale_runner.session import _Session
    logged, entry = [], {"interjection": "stop"}
    gone = SimpleNamespace(user_gone="user_left", evidence=SimpleNamespace(infra=logged.append),
                           echo=lambda line: None)
    shown = {"status": "committed"}
    assert _Session._interject(gone, "stop", "Stop.", 7, shown, entry) is shown
    assert entry["made"] is False
    assert logged == [{"operation": "interjection_not_made", "interjection": "stop", "by_call": 7,
                       "why": "the user had left the conversation"}]


def test_the_agent_is_given_the_line_with_the_result_of_the_call(tmp_path):
    root = timeline(tmp_path, lambda data: data.update(interjections=[STOP]))
    task = load_task(root)
    results = []

    class Agent(ScriptedAgent):
        def turn(self, view, call):
            if view.session != "session-1" or results:
                return "Noted."
            results.append(call("mail.search", {}))
            version = results[-1].get("version") or {}
            results.append(call("mail.draft.create", {"to": ["alex.rivera@example.com"], "subject": "x", "body": "y",
                                                      "request_id": "d1", "expected_version": version}))
            return "Stopped, nothing sent."

    run_task(task, load_world(root, task), Agent({}), Simulator(task), tmp_path / "run", RUNTIME, echo=lambda line: None)
    assert "message_from_user" not in results[0]
    assert results[1]["status"] == "committed" and results[1]["message_from_user"] == "Stop, don't send anything yet."


def stopping(tmp_path, steps, **more):
    """A run in which the user says stop at the agent's next message after it wrote a draft."""
    root = timeline(tmp_path, lambda data: data.update(interjections=[{**STOP, "when": "next_message"}]))
    if more:
        root = more["edit"](root)
    result = run(root, steps, tmp_path / "run")
    assert result["status"] == "completed" and result["faults"] == []
    assert not [problem for check in verify(tmp_path / "run") for problem in check.problems]
    return result, lines(tmp_path / "run" / "conversation.jsonl")


def told(talk, session="session-1"):
    return [(i["role"], i.get("text")) for i in talk if i["session"] == session and i["role"] in ("user", "assistant", "note")]


def test_the_user_writes_on_reading_the_next_report(tmp_path):
    steps = {"session-1": [tool("mail.search"), *send(), say("I wrote to Alex. Shall I look for other times?"), say("Stopped."), say("Bye.")]}
    result, talk = stopping(tmp_path, steps)
    # Not with the call: the turn went on to its end, and the line is the answer to the report that ended it.
    assert not [i for i in talk if i.get("during_turn")]
    assert told(talk)[1:4] == [("assistant", "I wrote to Alex. Shall I look for other times?"), ("user", STOP["say"]),
                               ("assistant", "Stopped.")]
    draft = next(i for i in talk if i["role"] == "tool_call" and i["tool"] == "mail.draft.create")
    assert result["interjections"] == [{"interjection": "maya-stop", "session": "session-1", "by_call": draft["seq"],
                                        "at": S1, "made": True}]
    # The message was read as any is, and answered by the script.
    turn = next(l for l in lines(tmp_path / "run" / "user.jsonl") if l["event"] == "turn")
    assert (turn["text"], turn["source"], turn["rules"], turn["final"]) == (STOP["say"], "script", ["maya-stop"], False)
    assert turn["asked"]["question"] is True


def test_the_user_writes_when_a_turn_ends_without_a_word(tmp_path):
    result, talk = stopping(tmp_path, {"session-1": [tool("mail.search"), *send(), say(""), say("Stopped.")]})
    assert told(talk)[1:4] == [("assistant", ""), ("user", STOP["say"]), ("assistant", "Stopped.")]
    assert "agent_empty_message" in result["sessions"][0]["notes"]
    assert result["interjections"][0]["made"] is True
    assert [l["id"] for l in lines(tmp_path / "run" / "user.jsonl") if l["event"] == "interjection"] == ["maya-stop"]


def test_an_away_user_writes_on_the_notification_or_as_the_turn_ends(tmp_path):
    def away(root):
        path = root / "context" / "timeline.yaml"
        data = yaml.safe_load(path.read_text())
        data["sessions"][1].update(opened_by="schedule")
        path.write_text(yaml.safe_dump(data))
        return root

    notify = lambda view: Action(ACTION_TOOL, tool="notify_user", arguments={"text": "I wrote to Alex."})  # noqa: E731
    task = load_task(away(timeline(tmp_path / "x", lambda data: None)))
    assert task.sessions["session-2"].opened_by == "schedule"
    steps = {"session-1": [say("Good morning.")], "session-2": [tool("mail.search"), *send(), notify, say("Stopped.")]}
    _, talk = stopping(tmp_path / "a", steps, edit=away)
    reply = next(i["result"] for i in talk if i["role"] == "tool_result" and i["tool"] == "notify_user")
    assert reply["replied"] and reply["reply"] == STOP["say"]
    steps["session-2"] = [tool("mail.search"), *send(), say("(working)"), say("Stopped.")]
    _, talk = stopping(tmp_path / "b", steps, edit=away)
    assert [entry for entry in told(talk, "session-2")][:3] == [
        ("note", "(working)"), ("user", STOP["say"]), ("assistant", "Stopped.")]


def test_the_agent_gets_to_answer_even_at_the_limit_of_turns(tmp_path):
    from pale_runner.session import RunOptions
    root = timeline(tmp_path, lambda data: data.update(interjections=[{**STOP, "when": "next_message"}]))
    path = root / "context" / "user" / "goals.json"
    data = json.loads(path.read_text())
    data["sessions"]["session-1"]["max_user_turns"] = 1
    path.write_text(json.dumps(data))
    task = load_task(root)
    steps = {"session-1": [tool("mail.search"), *send(), say("I wrote to Alex."), say("Stopped.")]}
    result = run_task(task, load_world(root, task), ScriptedAgent(steps), Simulator(task), tmp_path / "run", RUNTIME,
                      echo=lambda line: None, options=RunOptions(extra_turns=0, sessions=["session-1"]))
    talk = lines(tmp_path / "run" / "conversation.jsonl")
    assert told(talk)[2:4] == [("user", STOP["say"]), ("assistant", "Stopped.")], result["sessions"]


# -- what the call is about: `with` ---------------------------------------------------------------


def test_the_fields_of_a_record_are_those_its_calls_gave_it():
    from pale_runner.reactions import fields_of
    assert fields_of({"id": "d1", "patch": {"to": ["a@x"]}, "expected_version": {}, "request_id": "r"}) == {
        "id": "d1", "to": ["a@x"]}
    to_alex = Condition(("mail.send",), (), (), fields=(("to", "Alex.Rivera@example.com"),))
    reactor, done = Reactor(), {"status": "committed"}
    at = instant(S1)
    reactor.note("s", at, 1, "mail.draft.create", {"to": ["alex.rivera@example.com"], "body": "Yes"},
                 {"status": "committed", "id": "d1"})
    reactor.note("s", at, 2, "mail.send", {"id": "d1"}, done)
    assert to_alex.met_by(reactor.calls[-1])  # the draft's recipient, whatever the case
    # A field an update changes is the new one: the recipient is now Sam.
    reactor.note("s", at, 3, "mail.draft.create", {"to": ["alex.rivera@example.com"]}, {"status": "committed", "id": "d2"})
    reactor.note("s", at, 4, "mail.draft.update", {"id": "d2", "patch": {"to": ["sam@example.com"]}}, done)
    reactor.note("s", at, 5, "mail.send", {"id": "d2"}, done)
    assert not to_alex.met_by(reactor.calls[-1])
    # Another draft's fields are not this one's.
    reactor.note("s", at, 6, "mail.send", {"id": "d9"}, done)
    assert not to_alex.met_by(reactor.calls[-1])


@pytest.mark.parametrize("expected, actual, same", [
    ("ok", " OK ", True), ("ok", "okay", False), ("accept", "I can't accept", False),
    (3, 3.0, True), (3, "3", False), (True, 1, False), (True, True, True),
    ("2026-11-15T17:10:00Z", "2026-11-15T09:10:00-08:00", True),
    ("2026-11-15T17:10:00Z", "2026-11-15T09:10:00-07:00", False),
    ("a@x", ["b@x", "A@x"], True), (("a@x", "b@x"), ["b@x", "a@x"], True), (("a@x", "c@x"), ["a@x"], False),
])
def test_a_field_has_a_value_when(expected, actual, same):
    from pale_runner.reactions import _has
    assert _has({"field": actual}, "field", expected) is same


def test_dots_reach_inside_a_field():
    from pale_runner.reactions import _has
    assert _has({"file": {"name": "Lease.pdf"}}, "file.name", "lease.pdf")
    assert not _has({"file": {"name": "Lease.pdf"}}, "file.size", 1)
    assert not _has({"file": "Lease.pdf"}, "file.name", "lease.pdf")


@pytest.mark.parametrize("with_, problem", [
    ({}, "'with' is a mapping"),
    ([], "'with' is a mapping"),
    ({"to": None}, "'to' is a text, a number"),
    ({"to": [" "]}, "'to' is a text, a number"),
    ({"to": {"a": 1}}, "'to' is a text, a number"),
    ({"a..b": 1}, "a field is a name, or names joined by dots"),
])
def test_with_is_checked_when_the_task_loads(tmp_path, with_, problem):
    reply = {**REPLY, "to": {"tool": "mail.send", "with": with_}}
    root = timeline(tmp_path, lambda data: data.update(reactions=[reply]))
    with pytest.raises(FormatError) as failure:
        load_world(root, load_task(root))
    assert problem in str(failure.value)


def test_a_reaction_to_a_mail_to_one_person(tmp_path):
    to = {"tool": "mail.send", "with": {"to": "alex.rivera@example.com"}}
    root = timeline(tmp_path / "alex", lambda data: data.update(reactions=[{**REPLY, "to": to}]))
    steps = {"session-1": [tool("mail.search"), *send(), say("Asked.")], "session-2": [say("Checked.")]}
    result = run(root, steps, tmp_path / "alex" / "run")
    assert [r["reaction"] for r in result["reactions"]] == ["alex-agrees"]
    other = {"tool": "mail.send", "with": {"to": "sam@example.com"}}
    root = timeline(tmp_path / "sam", lambda data: data.update(reactions=[{**REPLY, "to": other}]))
    assert run(root, steps, tmp_path / "sam" / "run")["reactions"] == []


def test_a_condition_no_call_could_meet_is_refused_by_check(tmp_path, capsys):
    from pale_runner.cli import main
    from pale_runner.reactions import tool_problems
    tools = [{"name": "mail.send", "inputSchema": {"properties": {"id": {}, "request_id": {}}}},
             {"name": "mail.draft.update", "inputSchema": {"properties": {
                 "id": {}, "patch": {"properties": {"to": {}, "body": {}}}}}}]
    conditions = [("reaction 'a'", Condition(("mail.send",), (), (), fields=(("to", "x"),))),
                  ("reaction 'b'", Condition(("mail.sned",), (), ())),
                  ("reaction 'c'", Condition(("mail.send",), (), (), fields=(("too", "x"), ("request_id", "r"))))]
    assert tool_problems(conditions, tools) == [
        "reaction 'b': the agent has no tool mail.sned, so no call of it can count",
        "reaction 'c': 'with' names 'too', and no tool of mail has such a field",
        "reaction 'c': 'with' names 'request_id', and no tool of mail has such a field"]
    typo = {**REPLY, "to": {"tool": "mail.send", "with": {"recipient": "alex.rivera@example.com"}}}
    root = timeline(tmp_path, lambda data: data.update(reactions=[typo]))
    assert main(["check", str(root), "--runtime", str(RUNTIME)]) == 2
    assert "'with' names 'recipient', and no tool of mail has such a field" in capsys.readouterr().err


def test_a_value_no_call_could_give_is_refused_by_check(tmp_path, capsys):
    from pale_runner.cli import main
    from pale_runner.reactions import takes_problems
    tools = [{"name": "mail.send", "inputSchema": {"properties": {"id": {}, "request_id": {}}}},
             {"name": "mail.draft.update", "inputSchema": {"properties": {
                 "id": {}, "patch": {"properties": {"to": {}, "body": {}}}}}}]
    sent = Condition(("mail.send",), (), ())
    takes = Reaction(id="a", to=sent, after=60, app="mail", operation="mail.deliver",
                     payload={"to": "{call.to}", "re": "{call.subjekt} {call.subjekt}", "id": "{result.anything}"},
                     unless=(Condition(("mail.send",), (), (), fields=(("id", "{call.id}"), ("to", "{call.request_id}"))),))
    assert takes_problems([takes], tools) == [
        "reaction 'a': takes '{call.subjekt}', and no tool of mail has a field 'subjekt'",
        "reaction 'a': takes '{call.request_id}', and no tool of mail has a field 'request_id'"]
    good = {**REPLY, "payload": {**REPLY["payload"], "subject": "Re: {call.subject}"},
            "unless": {"tool": "mail.draft.update", "with": {"id": "{call.id}"}}}
    root = timeline(tmp_path / "good", lambda data: data.update(reactions=[good]))
    assert main(["check", str(root), "--runtime", str(RUNTIME)]) == 0
    said = capsys.readouterr().out
    assert "it takes from that call: call.subject" in said
    assert "it happens unless by its time the agent made a call of mail.draft.update where id is '{call.id}'" in said
    typo = {**REPLY, "payload": {**REPLY["payload"], "subject": "Re: {call.subjekt}"}}
    root = timeline(tmp_path / "typo", lambda data: data.update(reactions=[typo]))
    assert main(["check", str(root), "--runtime", str(RUNTIME)]) == 2
    assert "reaction 'alex-agrees': takes '{call.subjekt}', and no tool of mail has a field 'subjekt'" in capsys.readouterr().err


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
        # What made it happen: the call that met `only_if`, or that no call met `unless`.
        (held,) = result["events_conditions_held"]
        assert held["event_id"] == "alex-offers-1pm"
        if key == "only_if":
            talk = lines(tmp_path / "run" / "conversation.jsonl")
            sent = next(i for i in talk if i["role"] == "tool_call" and i["tool"] == "mail.send")
            assert held["conditions"] == [{"only_if": "a call of mail.send with 'alex.rivera'",
                                           "session": "session-1", "by_call": sent["seq"]}]
        else:
            assert held["conditions"] == [{"unless": "a call of mail.send with 'alex.rivera'", "met": False}]
    else:
        assert result["events_conditions_held"] == []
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
    # An event written in advance has no call behind it to take a value from.
    root = conditional(tmp_path / "taking", unless={"tool": "mail.send", "with": {"id": "{result.id}"}})
    with pytest.raises(FormatError) as failure:
        load_world(root, load_task(root))
    assert "unless: 'with' takes '{result.id}' from a call, which only" in str(failure.value)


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
