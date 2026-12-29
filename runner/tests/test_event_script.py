"""Events a task's own script makes from what the Apps hold (event_script.py).
Real runtime, no model."""

from __future__ import annotations

import json

import pytest
import yaml

from pale_user.schema import FormatError, load_task

from pale_runner import event_script
from pale_runner.cli import main
from pale_runner.event_script import EventScript, EventScriptError
from pale_runner.lifepack import pack
from pale_runner.state import state
from pale_runner.timeline import load_world
from pale_runner.verify import verify

from test_reactions import mails, run, send, timeline
from test_runner import RUNTIME, lines, pytestmark, say, tool  # noqa: F401

S1, S2 = "2026-11-15T09:10:00-08:00", "2026-11-15T15:30:00-08:00"
MAIL = """{ id: 'alex-yes', thread_id: 'design-review', account_id: 'mail-maya', from: 'alex.rivera@example.com',
  to: ['maya.main@example.com'], subject: 'Re: 1 pm', body: BODY, received_at: AT, folder: 'inbox', read: false,
  attachments: [] }"""
# Alex answers the mail the agent sent, quoting its subject: what he answers follows from what Mail holds.
ANSWERS = """
module.exports = ({ session, previous, apps }) => {
  if (session.id !== 'session-2') return [];
  const sent = apps.mail.data.messages.filter((m) => m.folder === 'sent' && m.to.includes('alex.rivera@example.com'));
  if (!sent.length) return [];
  const AT = '2026-11-15T12:00:00-08:00', BODY = 'About "' + sent[sent.length - 1].subject + '": yes.';
  return [{ id: 'alex-answers', app: 'mail', event: { at: AT, operation: 'mail.deliver', payload: %s } }];
};
""" % MAIL
ASKS = {"session-1": [tool("mail.search"), *send(), say("I asked Alex about 1 pm.")],
        "session-2": [tool("mail.search"), say("Alex agreed.")]}
SILENT = {"session-1": [tool("mail.search"), say("Looked.")], "session-2": [say("Checked.")]}


def scripted(tmp_path, source, name="world.cjs"):
    root = timeline(tmp_path, lambda data: data.update(event_script=name))
    (root / "context" / name).write_text(source)
    return root


# The same, written as packages of the public project write it: the event has an id of its own in the App
# (`evt-...`), and the script looks for what it made before among `delivered`, by the id it returned it with.
OWN_ID = """
module.exports = ({ session, apps, delivered, fixed }) => {
  if (delivered.some((event) => event.id === 'alex-answers')) return [];
  const sent = apps.mail.data.messages.filter((m) => m.folder === 'sent' && m.to.includes('alex.rivera@example.com'));
  if (session.id === 'session-1' || !sent.length) return [];
  const AT = '2026-11-15T12:00:00-08:00', BODY = JSON.stringify({ delivered: delivered.map((e) => e.id), fixed: fixed.map((e) => e.id) });
  return [{ id: 'alex-answers', app: 'mail', event: { event_id: 'evt-alex-answers', at: AT, operation: 'mail.deliver', payload: %s } }];
};
""" % MAIL


def test_the_script_and_the_verifier_know_an_event_by_the_id_the_script_gave_it(tmp_path):
    def named(data):
        data.update(event_script="world.cjs")
        # A timeline event with a second name, as `pale-run adopt` writes one whose package names it otherwise.
        data["events"][0]["id"] = "first-of-the-timeline"

    root = timeline(tmp_path, named)
    (root / "context" / "world.cjs").write_text(OWN_ID)
    first = yaml.safe_load((root / "context" / "timeline.yaml").read_text())["events"][0]["event_id"]
    result = run(root, ASKS, tmp_path / "run")
    # Asked again before session 3, the script finds its event among `delivered` and does not make it twice.
    assert result["status"] == "completed" and result["faults"] == []
    assert result["events_from_script"] == [{"id": "alex-answers", "event_id": "evt-alex-answers", "app": "mail",
                                             "at": "2026-11-15T12:00:00-08:00", "before_session": "session-2"}]
    assert result["events_known_as"] == {first: "first-of-the-timeline", "evt-alex-answers": "alex-answers"}
    # In the App and in the run's own lists it has the App's id.
    assert "evt-alex-answers" in result["sessions"][1]["events_applied"]
    told = json.loads(mails(tmp_path / "run", "session-2")["alex-yes"]["body"])
    assert "first-of-the-timeline" in told["delivered"] + told["fixed"] and first not in told["delivered"] + told["fixed"]
    # The verifier's file names both as the script was told them, with the App's id beside.
    listed = {event["id"]: event for event in state(tmp_path / "run")["delivered"]}
    assert listed["alex-answers"]["event_id"] == "evt-alex-answers" and listed["alex-answers"]["session"] == "session-2"
    assert listed["first-of-the-timeline"]["event_id"] == first
    assert all("event_id" not in event for name, event in listed.items() if name not in ("alex-answers", "first-of-the-timeline"))


@pytest.mark.parametrize("edit, said", [
    (lambda events: events[0].update(id="not a name"), "'id' is a short name of letters, digits"),
    (lambda events: [event.update(id="twice") for event in events[:2]], "id 'twice' is used twice"),
])
def test_a_second_name_that_cannot_be_one_is_refused(tmp_path, edit, said):
    root = timeline(tmp_path, lambda data: edit(data["events"]))
    with pytest.raises(FormatError) as refused:
        load_world(root, load_task(root))
    assert said in str(refused.value)


def test_an_event_follows_from_what_an_app_holds(tmp_path):
    result = run(scripted(tmp_path, ANSWERS), ASKS, tmp_path / "run")
    assert result["status"] == "completed" and result["faults"] == []
    assert result["events_from_script"] == [{"id": "alex-answers", "event_id": "alex-answers", "app": "mail",
                                             "at": "2026-11-15T12:00:00-08:00", "before_session": "session-2"}]
    # Applied with the timeline's own events, in order of time, before the session opens.
    assert result["sessions"][1]["events_applied"] == ["alex-answers", "alex-offers-1pm"]
    assert "alex-yes" not in mails(tmp_path / "run", "session-1")
    assert mails(tmp_path / "run", "session-2")["alex-yes"]["body"] == 'About "Design review": yes.'
    asked = [entry for entry in lines(tmp_path / "run" / "infra.jsonl") if entry["operation"] == "event_script"]
    assert [(entry["for_session"], entry["script"], entry["events"]) for entry in asked] == [
        ("session-1", "world.cjs", []),
        ("session-2", "world.cjs", [{"id": "alex-answers", "app": "mail", "at": "2026-11-15T12:00:00-08:00"}]),
        ("session-3", "world.cjs", [])]
    assert not [problem for check in verify(tmp_path / "run") for problem in check.problems]
    # A verifier of the task's own finds it among the events applied.
    assert ("alex-answers", "mail", "session-2") in [(e["id"], e["app"], e["session"]) for e in state(tmp_path / "run")["delivered"]]
    # The simulated user has seen it by the session they open next, like any other mail.
    opening = next(l for l in lines(tmp_path / "run" / "user.jsonl") if l["event"] == "opening" and l["session"] == "session-2")
    assert any("yes." in seen["text"] for seen in opening["seen"])


def test_an_agent_that_left_nothing_in_the_app_gets_no_event(tmp_path):
    result = run(scripted(tmp_path, ANSWERS), SILENT, tmp_path / "run")
    assert result["status"] == "completed" and result["events_from_script"] == []
    assert "alex-yes" not in mails(tmp_path / "run", "session-2")


def test_a_task_without_a_script_is_run_as_before(tmp_path):
    result = run(timeline(tmp_path, lambda data: None), ASKS, tmp_path / "run")
    assert result["events_from_script"] == []
    assert not [entry for entry in lines(tmp_path / "run" / "infra.jsonl") if entry["operation"] == "event_script"]


# What the script is given, written into an event so that the test can read it.
TELLS = """
module.exports = (input) => input.session.id !== 'session-2' ? [] : [{ id: 'told', app: 'mail', event: {
  at: '2026-11-15T12:00:00-08:00', operation: 'mail.deliver', payload: ((BODY, AT) => (%s))(JSON.stringify({
    keys: Object.keys(input).sort(), session: input.session, previous: input.previous, start: input.start,
    apps: Object.keys(input.apps).sort(), clock: input.apps.mail.virtual_now, said: input.chat.messages.map((m) => [m.role, m.session]),
    delivered: input.delivered, fixed: input.fixed, env: Object.keys(process.env).sort() }), '2026-11-15T12:00:00-08:00') } }];
""" % MAIL


def test_what_the_script_is_given(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-not-for-a-task")
    result = run(scripted(tmp_path, TELLS), ASKS, tmp_path / "run")
    assert result["status"] == "completed", result.get("problem")
    told = json.loads(mails(tmp_path / "run", "session-2")["alex-yes"]["body"])
    assert told["keys"] == ["apps", "chat", "delivered", "fixed", "previous", "session", "start"]
    assert told["session"] == {"id": "session-2", "at": S2} and told["previous"] == {"id": "session-1", "at": S1}
    assert told["start"] == result["start"] and told["apps"] == sorted(result["apps"]) and told["clock"] == S1
    # What was said in the session before, and nothing of the calls.
    assert told["said"] and {tuple(pair) for pair in told["said"]} == {("user", "session-1"), ("assistant", "session-1")}
    # The events applied so far with the session each came before, and the timeline's own that are due now.
    assert told["delivered"] == [{"id": "alex-asks-11", "at": "2026-11-15T09:05:00-08:00", "app": "mail", "session": "session-1"}]
    assert told["fixed"] == [{"id": "alex-offers-1pm", "at": "2026-11-15T14:20:00-08:00", "app": "mail"}]
    # None of the runner's environment: no key reaches a task's code.
    assert "OPENAI_API_KEY" not in told["env"] and set(told["env"]) <= {"PATH", "__CF_USER_TEXT_ENCODING"}  # macOS adds the second


def one(at="2026-11-15T12:00:00-08:00", ident="x", app="mail", **event):
    made = {"at": at, "operation": "mail.deliver", "payload": {}, **event}
    return "module.exports = () => [%s];" % json.dumps({"id": ident, "app": app, "event": made})


GIVEN = {"session": {"id": "session-2", "at": S2}, "previous": {"id": "session-1", "at": S1}, "start": S1,
         "apps": {}, "chat": {"messages": []}, "delivered": [], "fixed": []}


def ask(source, given=GIVEN, used=(), not_before=None):
    return EventScript("world.cjs", source).events(given, ["mail", "calendar"], list(used), not_before)


def test_what_the_script_returns_is_checked_before_anything_is_applied():
    assert ask(one()) == [{"id": "x", "app": "mail", "event": {
        "event_id": "x", "at": "2026-11-15T12:00:00-08:00", "operation": "mail.deliver", "payload": {}}}]
    # The event may name its own id in the App.
    assert ask(one(event_id="evt-x"))[0]["event"]["event_id"] == "evt-x"
    assert ask("module.exports = async () => [];") == []
    for source, problem in [
        ("module.exports = () => ({});", "must return a list"),
        ("module.exports = 3;", "must export one function"),
        ("module.exports = () => { throw new Error('no roster'); };", "failed: no roster"),
        ("syntax error here", "failed"),
        (one(ident="Not an id!"), "'id' is a short name"),
        (one(app="bank"), "'bank' is not an App of the task"),
        (one(operation=3), "needs an 'operation'"),
        (one(at="2026-11-15T12:00:00"), "'event.at' is a time with a UTC offset"),
        (one(at=S1), "outside the time between the sessions"),  # not after the session before
        (one(at="2026-11-15T15:31:00-08:00"), "outside the time between the sessions"),  # after this one
        ("module.exports = () => [%s, %s];" % ((json.dumps({"id": "x", "app": "mail", "event": {
            "at": S2, "operation": "o", "payload": {}}}),) * 2), "the id 'x' was used before"),
    ]:
        with pytest.raises(EventScriptError, match=problem):
            ask(source)
    with pytest.raises(EventScriptError, match="the id 'x' was used before"):
        ask(one(), used=["x"])
    with pytest.raises(EventScriptError, match="the id 'evt-x' was used before"):
        ask(one(event_id="evt-x"), used=["evt-x"])
    # Before the first session an event may be at the start itself, and not before it.
    first = {**GIVEN, "session": {"id": "session-1", "at": S1}, "previous": None, "start": "2026-11-15T09:00:00-08:00"}
    assert ask(one(at="2026-11-15T09:00:00-08:00"), first)
    with pytest.raises(EventScriptError, match="outside the time"):
        ask(one(at="2026-11-15T08:59:00-08:00"), first)
    # Where the agent let time pass in the session before, no event may be earlier than its end.
    with pytest.raises(EventScriptError, match="where the session before ended"):
        ask(one(), not_before="2026-11-15T12:30:00-08:00")


def test_a_script_that_does_not_end_is_stopped(monkeypatch):
    monkeypatch.setattr(event_script, "TIME_LIMIT", 1)
    with pytest.raises(EventScriptError, match="did not finish in 1 seconds"):
        ask("module.exports = () => { for (;;) {} };")


def test_a_script_that_fails_stops_the_run_and_is_not_the_agents_fault(tmp_path):
    result = run(scripted(tmp_path, one(app="bank")), ASKS, tmp_path / "run")
    assert result["status"] == "stopped" and "'bank' is not an App of the task" in result["problem"]
    assert result["sessions"] == [] and result["sessions_not_run"] == ["session-1", "session-2", "session-3"]


@pytest.mark.parametrize("name, written, problem", [
    ("world.cjs", False, "context/world.cjs cannot be read"),
    ("../solution/world.cjs", True, "names a file under context/"),
    ("world.py", True, "is a CommonJS module"),
    (3, False, "names a file under context/"),
])
def test_the_script_is_checked_when_the_task_loads(tmp_path, name, written, problem):
    root = timeline(tmp_path, lambda data: data.update(event_script=name))
    if written:
        target = (root / "context" / name).resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("module.exports = () => [];")
    task = load_task(root)
    with pytest.raises(FormatError) as raised:
        load_world(root, task)
    assert any(problem in line for line in raised.value.problems)


# Before the last session, a mail for every mail in the inbox: something an untouched world already has.
COUNTS = """
module.exports = ({ session, apps }) => session.id !== 'session-3' ? [] : [{ id: 'digest', app: 'mail', event: {
  at: session.at, operation: 'mail.deliver', payload: ((BODY, AT) => (%s))(
    String(apps.mail.data.messages.filter((m) => m.folder === 'inbox').length), session.at) } }];
""" % MAIL


def test_check_asks_the_script_of_a_world_nobody_acted_in(tmp_path, capsys):
    """`pale-run check` walks the timeline with no agent: the script is asked
    before each session as in a run, and what it returns is checked."""
    root = scripted(tmp_path, COUNTS)
    assert main(["check", str(root), "--runtime", str(RUNTIME)]) == 0
    out = capsys.readouterr().out
    assert out.count("world.cjs, asked with nothing done by the agent: no event") == 2
    assert "world.cjs, asked with nothing done by the agent: digest" in out and "event digest (mail, mail.deliver)" in out
    (root / "context" / "world.cjs").write_text(one(app="bank"))
    assert main(["check", str(root), "--runtime", str(RUNTIME)]) != 0
    assert "'bank' is not an App of the task" in "".join(capsys.readouterr())


def test_a_packed_task_keeps_its_script(tmp_path):
    root = scripted(tmp_path, ANSWERS)
    made = pack(root, tmp_path / "package", runtime=RUNTIME)
    packed = tmp_path / "package" / made["path"]
    assert (packed / "context" / "world.cjs").read_text() == ANSWERS
    assert load_world(packed, load_task(packed)).event_script == EventScript("world.cjs", ANSWERS)
    result = run(packed, ASKS, tmp_path / "run")
    assert [event["id"] for event in result["events_from_script"]] == ["alex-answers"]


# -- optional sessions: the script's second function ------------------------------------------------


def opening(tmp_path, opens, **session):
    """The task with session-2 optional, and `opens` the script's answer about it."""
    root = scripted(tmp_path, "module.exports = () => [];\nmodule.exports.opens = %s;\n" % opens)
    path = root / "context" / "timeline.yaml"
    data = yaml.safe_load(path.read_text())
    data["sessions"][1].update(optional=True, **session)
    path.write_text(yaml.safe_dump(data))
    return root


def second(result):
    return next((s for s in result["sessions"] if s["session"] == "session-2"), None)


def test_the_script_leaves_a_session_out_or_opens_it_from_what_was_said(tmp_path):
    # Held only when the agent told the user of Alex, and then opened with the agent's own words.
    opens = """({ session, next, chat, apps }) => {
      const said = chat.messages.filter((m) => m.role === 'assistant' && m.text.includes('Alex'));
      if (!said.length || session.id !== 'session-2' || next.id !== 'session-3' || !apps.mail.data) return null;
      return { at: '2026-11-15T13:00:00-08:00', opening: 'you said "' + said[0].text + '" - any news?' };
    }"""
    root = opening(tmp_path, opens)
    asks, silent = run(root, ASKS, tmp_path / "asks"), run(root, SILENT, tmp_path / "silent")
    assert asks["faults"] == [] and second(asks)["at"] == "2026-11-15T13:00:00-08:00"
    said = next(i for i in lines(tmp_path / "asks" / "conversation.jsonl")
                if i.get("session") == "session-2" and i["role"] in ("user", "event"))
    assert said["text"] == 'you said "I asked Alex about 1 pm." - any news?'
    (entry,) = asks["optional_sessions"]
    assert entry["held"] and entry["opening"] == said["text"] and entry["at"] == "2026-11-15T13:00:00-08:00"
    # The Apps were at that time, and what was due later came before the session after it.
    assert "alex-offers-1pm" not in second(asks)["events_applied"]
    assert "alex-offers-1pm" in asks["sessions"][2]["events_applied"]
    assert not [problem for check in verify(tmp_path / "asks") for problem in check.problems]
    assert second(silent) is None and silent["status"] == "completed" and silent["sessions_not_run"] == []
    assert silent["optional_sessions"] == [{"session": "session-2", "after": "session-1", "held": False,
                                            "why": "the task's event script did not open it"}]


def test_a_condition_comes_before_the_question(tmp_path):
    root = opening(tmp_path, "() => { throw new Error('asked'); }", only_if={"tool": "mail.send"})
    assert run(root, SILENT, tmp_path / "silent")["status"] == "completed"
    asked = run(root, ASKS, tmp_path / "asks")
    assert asked["status"] == "stopped" and "failed: asked" in asked["problem"]
    assert asked["sessions_not_run"] == ["session-2", "session-3"]


def test_what_opens_returns_is_checked():
    given = {"session": {"id": "session-2", "at": S2}, "previous": {"id": "session-1", "at": S1},
             "next": {"id": "session-3", "at": "2026-11-16T09:00:00-08:00"}, "start": S1, "apps": {},
             "chat": {"messages": []}, "delivered": []}

    def ask_opens(source):
        return EventScript("world.cjs", source).opens(given)

    def returning(value):
        return f"module.exports = () => []; module.exports.opens = () => ({value});"

    assert [ask_opens(returning(v)) for v in ("null", "false", "undefined", "true")] == [None, None, None, {}]
    assert ask_opens(returning("'2026-11-15T13:00:00-08:00'")) == {"at": "2026-11-15T13:00:00-08:00"}
    assert ask_opens(returning("{ at: null, opening: 'hi' }")) == {"opening": "hi"}
    for source, problem in [
        ("module.exports = () => [];", "exports no function `opens`"),
        (returning("3"), "returns null, true, a time, or"),
        (returning("{ when: 'x' }"), "returns null, true, a time, or"),
        (returning("{ opening: ' ' }"), "'opening' is a text, and not empty"),
        (returning("'tomorrow'"), "is not a time with a UTC offset"),
        (returning("'2026-11-15T13:00:00'"), "is not a time with a UTC offset"),
        (returning(json.dumps(S1)), "is not between the session before it and the one after it"),
        (returning("'2026-11-16T09:01:00-08:00'"), "is not between the session before it and the one after it"),
    ]:
        with pytest.raises(EventScriptError, match=problem):
            ask_opens(source)


def test_check_says_whether_an_optional_session_is_held_when_nothing_is_done(tmp_path, capsys):
    assert main(["check", str(opening(tmp_path / "a", "() => null")), "--runtime", str(RUNTIME)]) == 0
    said = capsys.readouterr().out
    assert "world.cjs, asked with nothing done by the agent whether session-2 is held: no" in said
    assert "--- session-3 at" in said
    assert main(["check", str(opening(tmp_path / "b", "undefined")), "--runtime", str(RUNTIME)]) == 2
    assert "exports no function `opens`" in capsys.readouterr().err


# -- an event the App refuses (`if_rejected: skip`) ---------------------------------------------------------------

REVIEW = {"id": "evt-review", "uid": "design-review@pale.example", "account_id": "calendar-maya",
          "calendar_id": "cal-personal", "title": "Design review", "start": "2026-11-16T10:00:00-08:00",
          "end": "2026-11-16T11:00:00-08:00", "timezone": "America/Los_Angeles", "organizer_person_id": "person-maya",
          "attendees": ["person-maya", "person-alex"], "location": "Room B", "status": "confirmed", "attachments": []}
# The organizer's change arrives, and then an older one after it: Calendar takes the first and refuses the second.
NEWER = {"app": "calendar", "event_id": "review-moved", "at": "2026-11-15T11:00:00-08:00", "operation": "calendar.upsert",
         "payload": {**REVIEW, "sequence": 3, "location": "Room C"}}
OLDER = {"app": "calendar", "event_id": "review-older", "at": "2026-11-15T12:00:00-08:00", "operation": "calendar.upsert",
         "payload": {**REVIEW, "sequence": 1, "location": "Room A"}}
SKIPPED = {"event_id": "review-older", "app": "calendar", "at": "2026-11-15T12:00:00-08:00", "status": "stale_event",
           "why": "Older event sequence", "during": "session-2"}


def refusing(tmp_path, **more):
    return timeline(tmp_path, lambda data: data["events"].extend([NEWER, {**OLDER, **more}]))


def test_an_event_the_app_refuses_stops_the_run_unless_the_task_lets_it_be_skipped(tmp_path):
    """Some events are about something that may not be there when their time
    comes: a slot taken from a reservation the agent never opened, a renewal
    reminder for a subscription it has cancelled already. The App refuses
    such an event. By default that is a defect of the task and the run
    stops; with `if_rejected: skip` the event has not happened and the run
    goes on, so that an agent that did nothing, or did the right thing early,
    gets a grade and not an error."""
    stopped = run(refusing(tmp_path / "a"), SILENT, tmp_path / "a" / "run")
    assert stopped["status"] == "stopped" and "'review-older'" in stopped["problem"] and "stale_event" in stopped["problem"]

    result = run(refusing(tmp_path / "b", if_rejected="skip"), SILENT, tmp_path / "b" / "run")
    assert result["status"] == "completed" and result["faults"] == []
    assert result["events_skipped"] == [SKIPPED]
    # It is not among the events applied, the ones around it were, and the App is as the event before left it.
    assert result["sessions"][1]["events_applied"] == ["review-moved", "alex-offers-1pm"] and result["events_not_applied"] == []
    kept = json.loads((tmp_path / "b" / "run" / "snapshots" / "session-2" / "calendar.json").read_text())
    assert next(e for e in kept["snapshot"]["data"]["events"] if e["id"] == "evt-review")["location"] == "Room C"
    assert not [problem for check in verify(tmp_path / "b" / "run") for problem in check.problems]
    made = state(tmp_path / "b" / "run")
    assert made["skipped"] == [{"id": "review-older", "app": "calendar", "at": "2026-11-15T12:00:00-08:00",
                                "status": "stale_event", "reason": "Older event sequence", "session": "session-2"}]
    assert "review-older" not in [event["id"] for event in made["delivered"]]


def test_a_task_may_name_the_refusals_it_lets_pass(tmp_path):
    named = run(refusing(tmp_path / "a", if_rejected={"skip": ["stale_event"]}), SILENT, tmp_path / "a" / "run")
    assert named["status"] == "completed" and named["events_skipped"] == [SKIPPED]
    # Refused with another status than the ones named: that was not foreseen, and the run stops.
    other = run(refusing(tmp_path / "b", if_rejected={"skip": ["not_due"]}), SILENT, tmp_path / "b" / "run")
    assert other["status"] == "stopped" and "stale_event" in other["problem"] and other["events_skipped"] == []


def test_an_event_that_is_not_in_order_is_never_skipped(tmp_path):
    """What Core itself turns away says the task or the run is wrong, not
    that the App refuses what the event is about: an operation the App does
    not have stops the run whatever the event says of being refused."""
    wrong = {**OLDER, "event_id": "no-such", "operation": "calendar.no_such_event", "if_rejected": "skip"}
    result = run(timeline(tmp_path, lambda data: data["events"].append(wrong)), SILENT, tmp_path / "run")
    assert result["status"] == "stopped" and "invalid_arguments" in result["problem"] and result["events_skipped"] == []


def test_check_says_which_events_an_untouched_world_refuses(tmp_path, capsys):
    assert main(["check", str(refusing(tmp_path, if_rejected="skip")), "--runtime", str(RUNTIME)]) == 0
    assert "event review-older at 2026-11-15T12:00:00-08:00: refused by calendar and skipped (if_rejected: skip): " \
           "Older event sequence" in capsys.readouterr().out


@pytest.mark.parametrize("written, problem", [
    ("ignore", "'if_rejected' is 'skip'"),
    ({"skip": []}, "'if_rejected' is 'skip'"),
    ({"skip": ["stale_event"], "else": "stop"}, "'if_rejected' is 'skip'"),
    ({"skip": ["stale_version"]}, "cannot skip ['stale_version']"),
    ({"skip": ["stale_event", "invalid_arguments"]}, "cannot skip ['invalid_arguments']"),
])
def test_what_an_event_says_of_being_refused_is_checked_when_the_task_loads(tmp_path, written, problem):
    root = refusing(tmp_path, if_rejected=written)
    with pytest.raises(FormatError) as raised:
        load_world(root, load_task(root))
    assert any(problem in line for line in raised.value.problems)


def watching(tmp_path, *events):
    """The agent is woken when Calendar takes an event between sessions."""
    def edit(data):
        data["wakeups"] = {"observe": {"events": ["calendar.upsert"], "max": 3}}
        data["events"].extend(events)
    return timeline(tmp_path, edit)


def test_a_refused_event_does_not_wake_the_agent(tmp_path):
    """An agent woken by "App activity" for an event the App turned away would
    be told of something that did not happen."""
    steps = {**SILENT, "arrival-1": [tool("calendar.list"), say("Seen.")], "session-3": [say("Done.")]}
    out = tmp_path / "run"
    result = run(watching(tmp_path, NEWER, {**OLDER, "if_rejected": "skip"}), steps, out)
    assert result["status"] == "completed" and result["faults"] == [], result.get("problem")
    # One wake-up, for the change Calendar took at 11:00; none at 12:00, where it refused the older one.
    assert [(s["session"], s["at"]) for s in result["sessions"]] == [
        ("session-1", S1), ("arrival-1", "2026-11-15T11:00:00-08:00"), ("session-2", S2),
        ("session-3", result["sessions"][-1]["at"])]
    assert result["sessions"][1]["events_applied"] == ["review-moved"]
    # The refused event is told of the session held next, and the mail due by then is applied there as written.
    assert result["events_skipped"] == [SKIPPED] and result["sessions"][2]["events_applied"] == ["alex-offers-1pm"]
    assert not [problem for check in verify(out) for problem in check.problems]
    made = state(out)
    assert [(e["id"], e["session"]) for e in made["delivered"]][1:3] == [("review-moved", "arrival-1"), ("alex-offers-1pm", "session-2")]


def test_an_event_that_may_be_refused_wakes_the_agent_when_the_app_takes_it(tmp_path):
    steps = {**SILENT, "arrival-1": [tool("calendar.list"), say("Seen.")], "session-3": [say("Done.")]}
    out = tmp_path / "run"
    result = run(watching(tmp_path, {**NEWER, "if_rejected": "skip"}), steps, out)
    assert result["status"] == "completed" and result["faults"] == [], result.get("problem")
    woken = result["sessions"][1]
    assert (woken["session"], woken["opened_by"], woken["at"]) == ("arrival-1", "event", "2026-11-15T11:00:00-08:00")
    assert woken["events_applied"] == ["review-moved"] and result["events_skipped"] == []
    opening = next(i for i in lines(out / "conversation.jsonl") if i["session"] == "arrival-1")
    assert opening["role"] == "event" and opening["text"] == "App activity: calendar.upsert"
    assert not [problem for check in verify(out) for problem in check.problems]
