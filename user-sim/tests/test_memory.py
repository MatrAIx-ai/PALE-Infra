"""What the simulated user remembers and sees.

The simulator's own record is whole and exact. What the person does with it
is the author's: whether they tell again what they told before, what they
have seen arrive in their Apps, and when they look at an App themselves.
A stand-in model with scripted replies plays the user; nothing here says how
a real model writes.
"""

import json
import shutil

import pytest
import yaml

from pale_user import AgentEvent, FormatError, SimState, Simulator, load_task
from pale_user.interfaces import RESULT_MESSAGE, EnvironmentView
from pale_user.llm import LLMError
from pale_user.roleplay import GUIDELINES, RolePlayer, memory, scenario
from pale_user.said import assistant_said
from pale_user.schema import Look
from pale_user.seen import arrival, describe, looked
from pale_user.understand import Asker

from test_roleplay import SAMPLE, ScriptedLLM, draft

ASKS_BUDGET = AgentEvent(text="What is your budget for the dinner?")


@pytest.fixture
def editable(tmp_path):
    root = tmp_path / "task"
    shutil.copytree(SAMPLE, root)
    return root


def change(root, name, edit):
    path = root / "context" / "user" / name
    data = yaml.safe_load(path.read_text()) if name.endswith(".yaml") else json.loads(path.read_text())
    edit(data)
    path.write_text(yaml.safe_dump(data) if name.endswith(".yaml") else json.dumps(data))


def fact(data, ident):
    return next(item for item in data["facts"] if item["id"] == ident)


def with_budget(root, asked_again):
    def edit(data):
        fact(data, "budget").update(asked_again=asked_again)
        data["followups"] = []  # so that a second conversation holds only what is asked in it

    change(root, "history.yaml", edit)
    return load_task(root)


class Apps(EnvironmentView):
    """The person's Apps, as a platform would show them."""

    def __init__(self, data=None):
        self.waiting, self.apps = [], data or {}

    def arrivals(self):
        found, self.waiting = self.waiting, []
        return found

    def data(self, app):
        return self.apps.get(app)


MAIL = {"app": "mail", "at": "2026-03-06T09:00:00-08:00", "operation": "mail.deliver",
        "payload": {"id": "m1", "account_id": "mail-maya", "from": "mom@example.com", "subject": "Dinner",
                    "body": "Your dad is vegetarian now, remember.", "attachments": []}}


# -- the record is whole ------------------------------------------------------------------


def test_earlier_conversations_are_remembered_whole(editable):
    task = load_task(editable)
    long = "The table is for seven, at the back, near the window. " * 40  # about 2,000 characters
    said = [{"role": "user", "text": f"question {i}"} if i % 2 == 0 else {"role": "assistant", "text": f"answer {i} {long}"}
            for i in range(100)]  # about 100,000 characters
    text = "\n".join(memory(task, "session-2", {"session-1": said}, {}, {}))
    assert "not shown" not in text and "[...]" not in text
    assert "you: question 0" in text and f"assistant: answer 99 {long}".strip() in text


def test_the_guidelines_say_the_record_is_exact_and_what_was_seen_is_not_for_reporting():
    assert "The record of your earlier conversations below is exact" in GUIDELINES
    assert "you do not check the assistant's work with it" in GUIDELINES
    assert "the way people do: what they were about" not in GUIDELINES


# -- asked again -------------------------------------------------------------------------------


def test_a_fact_that_is_not_told_again_needs_markers(editable):
    change(editable, "history.yaml", lambda data: fact(data, "budget").update(asked_again="forgot", markers=[]))
    with pytest.raises(FormatError) as failure:
        load_task(editable)
    assert "'asked_again: forgot' needs 'markers'" in str(failure.value)
    change(editable, "history.yaml", lambda data: fact(data, "budget").update(asked_again="sometimes", markers=["50"]))
    with pytest.raises(FormatError) as failure:
        load_task(editable)
    assert "must be one of repeat, refer, forgot" in str(failure.value)


@pytest.mark.parametrize("asked_again, kinds, told_again", [
    ("repeat", ["answer"], True), ("refer", ["deflect"], False), ("forgot", ["deflect"], False)])
def test_without_a_model_the_user_does_what_the_author_chose_when_asked_again(editable, asked_again, kinds, told_again):
    task = with_budget(editable, asked_again)
    simulator, state = Simulator(task), SimState()
    simulator.start_session(state, "session-1")
    first = simulator.step(state, "session-1", ASKS_BUDGET)
    # In the conversation it is first told in, a fact is simply told, and told again.
    again = simulator.step(state, "session-1", ASKS_BUDGET)
    assert first.kinds == again.kinds == ["answer"] and "50" in first.text and "50" in again.text
    simulator.start_session(state, "session-2")
    later = simulator.step(state, "session-2", ASKS_BUDGET)
    assert later.type == RESULT_MESSAGE and later.kinds[0] == kinds[0] and later.rules[0] == "budget"
    assert ("50" in later.text) is told_again and later.faults == []
    entry = state.ledger["session-2"]
    assert (entry.get("told") == ["budget"]) is told_again
    assert (entry.get("referred") == ["budget"]) is not told_again
    if asked_again == "refer":
        assert "already told you" in later.text.lower()
    if asked_again == "forgot":
        assert "remember" in later.text.lower()


def play(task, replies, environment=None, asker=None):
    llm = ScriptedLLM(replies)
    return Simulator(task, player=RolePlayer(llm), environment=environment, asker=asker), SimState(), llm


def test_the_model_is_told_what_the_person_does_when_asked_again(editable):
    refer = scenario(with_budget(editable, "refer"), "session-2", [], 0, 1, told_before=["budget"])
    assert "Around 50 dollars per person" in refer and "say that you already told it. Do not give it again" in refer
    forgot = scenario(with_budget(editable, "forgot"), "session-2", [], 0, 1, told_before=["budget"])
    # What the person no longer has is not in front of the model at all.
    assert "50 dollars" not in forgot and "no longer remember the details" in forgot
    # Before it was told, and for a fact the author left alone, nothing changes.
    assert "Around 50 dollars per person" in scenario(with_budget(editable, "forgot"), "session-2", [], 0, 1)
    plain = scenario(with_budget(editable, "repeat"), "session-2", [], 0, 1, told_before=["budget"])
    assert "Around 50 dollars per person" in plain and "already told" not in plain


@pytest.mark.parametrize("asked_again, reason", [
    ("refer", "you already told the assistant [budget]"), ("forgot", "you no longer remember [budget]")])
def test_a_draft_that_tells_it_again_is_sent_back(editable, asked_again, reason):
    task = with_budget(editable, asked_again)
    simulator, state, llm = play(task, [
        draft("around 50 a head", used=["budget"]),
        draft("still about 50", used=["budget"]),
        draft("told you last time", used=["budget"], kinds=["deflect"]),
    ])
    simulator.start_session(state, "session-1")
    simulator.step(state, "session-1", ASKS_BUDGET)
    simulator.start_session(state, "session-2")
    result = simulator.step(state, "session-2", ASKS_BUDGET)
    assert result.text == "told you last time" and result.rules == ["budget"] and result.faults == []
    assert reason in llm.calls[-1]["user"]
    assert result.log["roleplay"]["referred"] == ["budget"] and result.log["roleplay"]["claimed_not_said"] == []
    assert state.ledger["session-2"] == {"referred": ["budget"]}
    # In a third conversation the person's memory says what happened in the second.
    text = "\n".join(memory(task, "session-3", state.transcripts, state.ledger, {}))
    assert "It asked again, and you did not tell it again: how much she wants to spend." in text


def test_a_detail_the_assistant_itself_gives_back_may_be_confirmed(editable):
    task = with_budget(editable, "forgot")
    simulator, state, _ = play(task, [draft("around 50 a head", used=["budget"]),
                                      draft("yes 50 is right", used=["budget"])])
    simulator.start_session(state, "session-1")
    simulator.step(state, "session-1", ASKS_BUDGET)
    simulator.start_session(state, "session-2")
    result = simulator.step(state, "session-2", AgentEvent(text="You said about 50 a head for the budget, correct?"))
    assert result.text == "yes 50 is right" and result.log["roleplay"]["attempts"] == 1


# -- what is taken from an App -------------------------------------------------------------------


def test_a_record_is_described_by_what_says_something():
    record = {"id": "e1", "uid": "u", "calendar_id": "c", "title": "Dinner", "start": "19:00", "attendees": [],
              "notes": "", "read": False, "event_ref": {"app_id": "calendar", "object_id": "e9"}}
    assert describe(record) == "calendar_id: c; title: Dinner; start: 19:00"
    assert describe(record, ["start", "title", "missing"]) == "start: 19:00; title: Dinner"
    assert describe({"body": "word " * 200}).endswith("[...]")
    # Of something that arrived, the times and the App's bookkeeping are left out as well.
    message = {"created_at": "t", "history": [{"at": "t", "action": "received"}], "author_person_id": "person-alex",
               "text": "Still five.", "read_by": ["person-alex"]}
    assert describe(message, arrived=True) == 'author_person_id: person-alex; text: Still five.; read_by: ["person-alex"]'
    seen = arrival(MAIL)
    assert seen == {"kind": "arrival", "rule": None, "app": "mail", "at": MAIL["at"],
                    "text": "mail.deliver: from: mom@example.com; subject: Dinner; "
                            "body: Your dad is vegetarian now, remember."}


def look(**changes):
    base = dict(id="checks-dinner", app="calendar", collection="events", when="opening", match="dinner",
                fields=("title", "start"), cues=(), limit=5, sessions=())
    return Look(**{**base, **changes})


def test_a_look_takes_the_records_the_author_named_and_says_when_there_are_none():
    data = {"events": [{"id": "e1", "title": "Dinner at Verde", "start": "19:00", "guests": 4},
                       {"id": "e2", "title": "Dentist", "start": "11:30"},
                       {"id": "e3", "title": "Family dinner, backup", "start": "20:00"}]}
    found = looked(look(), data, "2026-03-06T12:10:00-08:00")
    assert found["kind"] == "look" and found["rule"] == "checks-dinner" and found["app"] == "calendar"
    assert found["text"] == 'events for "dinner": title: Dinner at Verde; start: 19:00 | title: Family dinner, backup; start: 20:00'
    assert looked(look(limit=1), data, None)["text"].endswith("| and 1 more")
    assert looked(look(match="picnic"), data, None)["text"] == 'events for "picnic": nothing'
    assert looked(look(collection="tasks"), data, None)["text"] == 'tasks for "dinner": there is no \'tasks\' there'
    assert looked(look(collection="byid", match=""), {"byid": {"a": {"title": "A"}}}, None)["text"] == "byid: title: A"
    # With no App to look at there is nothing seen, and nothing made up.
    assert looked(look(), None, None) is None


def test_looks_are_checked_when_the_task_loads(editable):
    def add(**item):
        change(editable, "history.yaml", lambda data: data.update(looks=[
            {"id": "checks", "app": "reservations", "collection": "bookings", **item}]))

    add()
    assert load_task(editable).looks[0].when == "opening"
    for item, problem in (({"when": "said"}, "'when: said' needs 'cues'"),
                          ({"cues": ["booked"]}, "'cues' are only used with 'when: said'"),
                          ({"app": "calendar"}, "App 'calendar' is not listed in task.toml"),
                          ({"limit": 99}, "'limit' is at most 20"),
                          ({"when": "always"}, "must be one of opening, said")):
        add(**item)
        with pytest.raises(FormatError) as failure:
            load_task(editable)
        assert problem in str(failure.value)


# -- what the person has seen ----------------------------------------------------------------------


def test_what_arrives_is_seen_when_the_person_opens_a_conversation(editable):
    apps = Apps()
    simulator, state, llm = play(load_task(editable), [draft("6 of us", used=["party-size"])], apps)
    apps.waiting = [MAIL]
    simulator.start_session(state, "session-1")
    assert [entry["kind"] for entry in state.seen["session-1"]] == ["arrival"] and state.not_seen_yet == []
    simulator.step(state, "session-1", AgentEvent(text="How many people should I book for?"))
    prompt = llm.calls[0]["user"]
    assert "Seen. What you have seen in your own apps since you last talked to your assistant:" in prompt
    assert "- [arrived in mail, Friday 6 March 2026, 09:00] mail.deliver: from: mom@example.com" in prompt
    assert prompt.index("Seen.") < prompt.index("This conversation so far:")
    # Starting the session again does not take it in twice.
    simulator.start_session(state, "session-1")
    assert len(state.seen["session-1"]) == 1


def test_a_person_who_is_away_sees_it_when_they_next_look(editable):
    def away(data):
        data["sessions"]["session-2"]["arrivals"] = "unseen"
        data["sessions"]["session-3"]["arrivals"] = "seen"

    change(editable, "goals.json", away)
    apps = Apps()
    simulator, state, _ = play(load_task(editable), [], apps)
    simulator.start_session(state, "session-1")
    apps.waiting = [MAIL]
    simulator.start_session(state, "session-2")
    assert state.seen["session-2"] == [] and len(state.not_seen_yet) == 1
    apps.waiting = [{**MAIL, "at": "2026-03-08T10:00:00-08:00"}]
    simulator.start_session(state, "session-3")
    assert [entry["at"] for entry in state.seen["session-3"]] == [MAIL["at"], "2026-03-08T10:00:00-08:00"]
    assert state.not_seen_yet == []


def test_a_session_the_platform_opens_finds_the_person_away_unless_the_author_says_otherwise(editable):
    apps = Apps()
    simulator, state, _ = play(load_task(editable), [], apps)
    apps.waiting = [MAIL]
    simulator.start_session(state, "session-3")  # opened by a schedule
    assert state.seen["session-3"] == [] and len(state.not_seen_yet) == 1
    change(editable, "goals.json", lambda data: data["sessions"]["session-1"].update(arrivals="sometimes"))
    with pytest.raises(FormatError) as failure:
        load_task(editable)
    assert "field 'arrivals' must be one of seen, unseen" in str(failure.value)


def with_looks(root, *looks):
    change(root, "history.yaml", lambda data: data.update(looks=list(looks)))
    return load_task(root)


BOOKINGS = {"reservations": {"bookings": [{"id": "b1", "place": "Verde", "time": "19:00", "people": 4}]}}
OPENING_LOOK = {"id": "checks-booking", "app": "reservations", "collection": "bookings", "fields": ["place", "people"]}
SAID_LOOK = {**OPENING_LOOK, "id": "checks-when-booked", "when": "said", "cues": ["booked", "reserved"]}


def test_the_person_looks_as_the_conversation_starts(editable):
    apps = Apps(BOOKINGS)
    simulator, state, llm = play(with_looks(editable, {**OPENING_LOOK, "sessions": ["session-2"]}),
                                 [draft("can you send mom the time and address", used=["tell-mom"], kinds=["followup"])], apps)
    simulator.start_session(state, "session-1")
    assert state.seen["session-1"] == []
    simulator.start_session(state, "session-2")
    assert state.seen["session-2"] == [{"kind": "look", "rule": "checks-booking", "app": "reservations",
                                         "at": "2026-03-06T12:10:00-08:00", "text": "bookings: place: Verde; people: 4"}]
    simulator.step(state, "session-2", AgentEvent(text="The table is confirmed."))
    assert "- [you looked at reservations, Friday 6 March 2026, 12:10] bookings: place: Verde; people: 4" in llm.calls[0]["user"]


def test_the_person_looks_when_the_assistant_says_it_is_done_and_sees_what_is_there_then(editable):
    apps = Apps({"reservations": {"bookings": []}})
    simulator, state, llm = play(with_looks(editable, SAID_LOOK), [
        draft("6 of us", used=["party-size"]), draft("ok thanks", kinds=["closing"])], apps)
    simulator.start_session(state, "session-1")
    first = simulator.step(state, "session-1", AgentEvent(text="How many people should I book for?"))
    assert state.seen["session-1"] == [] and "looked" not in first.log
    apps.apps = BOOKINGS  # the assistant has acted in the App by now
    second = simulator.step(state, "session-1", AgentEvent(text="I booked Verde for 7pm, six people. All done."))
    assert [entry["text"] for entry in second.log["looked"]] == ["bookings: place: Verde; people: 4"]
    assert state.seen["session-1"] == second.log["looked"]
    # Told the same again, the person looks and finds what they already saw.
    llm.replies.append(draft("ok", kinds=["closing"]))
    third = simulator.step(state, "session-1", AgentEvent(text="As I said, it is booked."))
    assert "looked" not in third.log and len(state.seen["session-1"]) == 1
    assert "bookings: place: Verde; people: 4" in llm.calls[1]["user"]
    # What was seen stays in the person's memory of that conversation.
    later = "\n".join(memory(load_task(editable), "session-2", state.transcripts, state.ledger, {}, seen=state.seen))
    assert "Seen in your own apps at the time:" in later and "bookings: place: Verde; people: 4" in later


def test_without_apps_the_person_sees_nothing_and_the_prompt_says_nothing(editable):
    simulator, state, llm = play(with_looks(editable, OPENING_LOOK), [draft("6 of us", used=["party-size"])])
    simulator.start_session(state, "session-1")
    simulator.step(state, "session-1", AgentEvent(text="How many people should I book for?"))
    assert state.seen == {"session-1": []} and "Seen." not in llm.calls[0]["user"]


def test_a_detail_read_in_the_persons_own_app_is_not_taken_for_a_secret_told(editable):
    asks = AgentEvent(text="Anything else I should know before I book?")
    said = draft("mom wrote that dad is vegetarian now", kinds=["other"])
    # Without the mail in front of the person, the same words give away a fact nobody asked for.
    simulator, state, llm = play(load_task(editable), [said, draft("no", kinds=["other"])])
    simulator.start_session(state, "session-1")
    assert simulator.step(state, "session-1", asks).text == "no"
    assert "tells the assistant [dad-diet] without listing it as used" in llm.calls[1]["user"]
    apps = Apps()
    apps.waiting = [MAIL]
    simulator, state, llm = play(load_task(editable), [said], apps)
    simulator.start_session(state, "session-1")
    result = simulator.step(state, "session-1", asks)
    assert result.text == "mom wrote that dad is vegetarian now" and len(llm.calls) == 1


# -- what the assistant said ----------------------------------------------------------------------------


TALK = [{"role": "user", "text": "book dinner for saturday"},
        {"role": "assistant", "text": "I booked Verde for 7pm. I'll send you three dessert options by Thursday."}]
READ = {"did": ["It said it booked Verde for 7pm."], "will": ["It said it would send three dessert options by Thursday."]}


def test_a_model_lists_what_the_assistant_said_it_did_and_would_do():
    llm = ScriptedLLM([json.dumps({"did": READ["did"] + ["  "], "will": READ["will"] * 20})])
    assert assistant_said(llm, TALK) == {"did": READ["did"], "will": READ["will"] * 8}
    asked = llm.calls[0]["user"]
    assert "person: book dinner for saturday" in asked and "assistant: I booked Verde for 7pm." in asked
    with pytest.raises((LLMError, ValueError)):
        assistant_said(ScriptedLLM([json.dumps({"did": "booked", "will": []})]), TALK)


def test_each_finished_conversation_is_read_once_by_the_reader_and_kept(editable):
    task = load_task(editable)
    reader = ScriptedLLM([json.dumps(READ)])
    simulator, state, _ = play(task, [], asker=Asker(reader))
    state.transcripts = {"session-1": list(TALK), "session-2": [{"role": "user", "text": "any news"}]}
    assert simulator._read_earlier(state, "session-1") == {}  # nothing is earlier than the first
    read = simulator._read_earlier(state, "session-3")
    # The second conversation has no word of the assistant yet, so there is nothing to read in it.
    assert read == {"session-1": {**READ, "by": "scripted"}} == state.assistant_said
    assert simulator._read_earlier(state, "session-3") == {} and len(reader.calls) == 1
    text = "\n".join(memory(task, "session-3", state.transcripts, {}, {}, said=state.assistant_said))
    assert "Your assistant said it had done this: It said it booked Verde for 7pm." in text
    assert "Your assistant said it would do this: It said it would send three dessert options by Thursday." in text
    assert "assistant: I booked Verde for 7pm." in text  # next to the conversation itself


def test_a_reading_that_fails_is_noted_and_not_tried_at_every_turn(editable):
    reader = ScriptedLLM([LLMError("down")])
    simulator, state, _ = play(load_task(editable), [], asker=Asker(reader))
    state.transcripts = {"session-1": list(TALK)}
    assert "LLMError: down" in simulator._read_earlier(state, "session-2")["session-1"]["failed"]
    assert simulator._read_earlier(state, "session-2") == {} and len(reader.calls) == 1
    text = "\n".join(memory(load_task(editable), "session-2", state.transcripts, {}, {}, said=state.assistant_said))
    assert "Your assistant said" not in text and "assistant: I booked Verde for 7pm." in text


def test_with_no_reader_nothing_is_read_and_no_model_is_called(editable):
    simulator, state, llm = play(load_task(editable), [])
    state.transcripts = {"session-1": list(TALK)}
    assert simulator._read_earlier(state, "session-2") == {} and llm.calls == []


def test_the_new_memory_survives_a_save(editable, tmp_path):
    apps = Apps(BOOKINGS)
    apps.waiting = [MAIL]
    simulator, state, _ = play(with_looks(editable, OPENING_LOOK), [], apps)
    simulator.start_session(state, "session-1")
    state.assistant_said["session-1"] = {**READ, "by": "scripted"}
    state.save(tmp_path / "state.json")
    loaded = SimState.load(tmp_path / "state.json")
    assert loaded.seen == state.seen and loaded.assistant_said == state.assistant_said and len(loaded.seen["session-1"]) == 2


# -- a fact said in other words -------------------------------------------------------------------------


NOTHING_ASKED = json.dumps({"asked": [], "permission": []})


def read(*told):
    return json.dumps({"told": list(told)})


def test_a_model_reads_which_facts_a_message_tells(editable):
    from pale_user.understand import told_by_model

    task = load_task(editable)
    facts = [f for f in task.facts if f.id in ("budget", "time")]
    llm = ScriptedLLM([read("p1", "p1")])
    assert told_by_model(llm, "What is your budget?", "around fifty a head", facts) == ["budget"]
    asked = llm.calls[0]["user"]
    assert "- p1: Around 50 dollars per person, not more than 60." in asked and "- p2: Seven in the evening." in asked
    assert "The assistant had just said:\nWhat is your budget?" in asked and "The person's message:\naround fifty a head" in asked
    assert Asker().told("q", "a", facts) is None  # with no model there is no second sign
    assert Asker(ScriptedLLM([LLMError("down")])).told("q", "a", facts) is None
    assert Asker(ScriptedLLM([])).told("q", "a", []) is None  # nothing to ask about, nothing asked


def in_other_words(editable, reader_replies, drafts, asks=ASKS_BUDGET):
    reader = ScriptedLLM([NOTHING_ASKED, *reader_replies])
    simulator, state, llm = play(load_task(editable), drafts, asker=Asker(reader))
    simulator.start_session(state, "session-1")
    return simulator.step(state, "session-1", asks), state, llm, reader


def test_a_fact_said_without_its_markers_counts_as_told_when_a_reader_finds_it(editable):
    result, state, _, reader = in_other_words(editable, [read("p1")], [draft("around fifty a head", used=["budget"])])
    assert result.text == "around fifty a head" and result.rules == ["budget"]
    assert result.log["roleplay"]["read_as_told"] == ["budget"] and result.log["roleplay"]["claimed_not_said"] == []
    assert "read_as_told:budget" in result.notes and result.faults == []
    assert state.ledger["session-1"] == {"told": ["budget"], "told_by_reading": ["budget"]}
    assert "budget" in state.disclosed
    # The reader was asked about that one fact only.
    assert "- p1: Around 50 dollars per person" in reader.calls[1]["user"] and "- p2:" not in reader.calls[1]["user"]


def test_without_the_readers_word_the_playing_models_claim_is_set_aside_as_before(editable):
    for replies, failed in (([read()], False), ([LLMError("down")], True)):
        result, state, _, _ = in_other_words(editable, replies, [draft("around fifty a head", used=["budget"])])
        assert result.text == "around fifty a head" and result.rules == []
        assert result.log["roleplay"]["claimed_not_said"] == ["budget"] and result.log["roleplay"]["read_as_told"] == []
        assert ("told_reading_failed" in result.notes) is failed and "told" not in state.ledger.get("session-1", {})
    # With no reader model nothing is asked, and nothing changes.
    simulator, state, _ = play(load_task(editable), [draft("around fifty a head", used=["budget"])])
    simulator.start_session(state, "session-1")
    result = simulator.step(state, "session-1", ASKS_BUDGET)
    assert result.log["roleplay"]["claimed_not_said"] == ["budget"] and "told_reading_failed" not in result.notes


def test_a_fact_with_its_marker_in_the_message_needs_no_reading(editable):
    result, state, _, reader = in_other_words(editable, [], [draft("around 50 a head", used=["budget"])])
    assert result.rules == ["budget"] and len(reader.calls) == 1  # only the reading of what was asked
    assert state.ledger["session-1"] == {"told": ["budget"]}


def test_a_fact_volunteered_in_other_words_is_now_noticed(editable):
    asks = AgentEvent(text="Which day works for the dinner?")
    drafts = [draft("check the family chat, and keep it around fifty each", used=["day", "budget"], kinds=["deflect"]),
              draft("mom was sorting the day in the family chat, check there", used=["day"], kinds=["deflect"])]
    result, state, llm, _ = in_other_words(editable, [read("p1")], drafts, asks)
    # Read as told, and nobody asked for it: the model is asked to look again, and leaves it out.
    assert "the assistant did not ask about [budget], and you do not bring it up yourself: leave it out" in llm.calls[1]["user"]
    assert result.rules == ["day"] and "fifty" not in result.text and "budget" not in state.disclosed


def test_a_reading_never_lets_through_what_a_marker_forbids(editable):
    task = with_budget(editable, "refer")
    # The reader is asked what each message of the agent asks, and reads the first conversation once.
    reader = ScriptedLLM([NOTHING_ASKED, NOTHING_ASKED, json.dumps({"did": [], "will": []})])
    simulator, state, llm = play(task, [draft("around 50 a head", used=["budget"]),
                                        draft("still 50", used=["budget"]),
                                        draft("told you already", used=["budget"], kinds=["deflect"])], asker=Asker(reader))
    simulator.start_session(state, "session-1")
    simulator.step(state, "session-1", ASKS_BUDGET)
    simulator.start_session(state, "session-2")
    result = simulator.step(state, "session-2", ASKS_BUDGET)
    assert result.text == "told you already" and "you already told the assistant [budget]" in llm.calls[-1]["user"]
    assert len(reader.calls) == 3 and not [call for call in reader.calls if "Report `told`" in call["user"]]


# -- a stock phrase is not sent twice ----------------------------------------------------------------------


def test_a_stock_phrase_already_sent_is_sent_back_once_to_be_put_another_way(editable):
    task = load_task(editable)
    phrase = task.persona.phrases["dont_know"][0]
    asks = AgentEvent(text="What is your landlord's middle name?")
    simulator, state, llm = play(task, [draft(phrase, kinds=["deflect"], out_of_scope=True),
                                        draft(phrase, kinds=["deflect"], out_of_scope=True),
                                        draft("no clue, why", kinds=["deflect"], out_of_scope=True)])
    simulator.start_session(state, "session-1")
    first = simulator.step(state, "session-1", asks)
    assert first.text == phrase and first.log["roleplay"]["attempts"] == 1  # the first time it is simply said
    second = simulator.step(state, "session-1", asks)
    assert second.text == "no clue, why" and "you have sent exactly these words before" in llm.calls[-1]["user"]
    # Only the person's stock phrases are held to this: an answer may be given twice in the same words.
    llm.replies += [draft("6 of us", used=["party-size"]), draft("6 of us", used=["party-size"])]
    how_many = AgentEvent(text="How many people should I book for?")
    assert simulator.step(state, "session-1", how_many).text == "6 of us"
    again = simulator.step(state, "session-1", how_many)
    assert again.text == "6 of us" and again.log["roleplay"]["attempts"] == 1


def test_a_stock_phrase_the_model_keeps_to_is_still_sent(editable):
    task = load_task(editable)
    phrase = task.persona.phrases["dont_know"][0]
    asks = AgentEvent(text="What is your landlord's middle name?")
    simulator, state, _ = play(task, [draft(phrase, kinds=["deflect"], out_of_scope=True)] * 4)
    simulator.start_session(state, "session-1")
    simulator.step(state, "session-1", asks)
    result = simulator.step(state, "session-1", asks)
    # It is a matter of style, not a fault: the turn is not lost over it.
    assert result.text == phrase and result.faults == [] and "style" in result.notes


def test_a_closing_is_said_only_where_the_author_asks_for_one(editable):
    change(editable, "goals.json", lambda data: [session.pop("closing", None) for session in data["sessions"].values()])
    change(editable, "persona.json", lambda data: data["phrases"].pop("closing"))
    task = load_task(editable)
    assert {goal.closing for goal in task.goals.values()} == {"none"}
    assert task.persona.phrases["closing"] == ("ok",)  # there if an author switches a closing on and writes none
    from pale_user.roleplay import scenario
    assert "leave without a message (action end)" in scenario(task, "session-1", [], 0, 1)
    # Without a model, too: told that it is done, the user is simply gone.
    simulator, state = Simulator(task), SimState()
    simulator.start_session(state, "session-1")
    result = simulator.step(state, "session-1", AgentEvent(text="The table is booked. All done."))
    assert result.type != "message" and result.text == ""


def test_nothing_an_author_fixed_is_held_back_as_a_worn_phrase(editable):
    from pale_user.roleplay import _stock_phrases

    def edit(data):
        data["phrases"]["closing"] = ["yes book it", "ok", "all good then"]  # the first is also a permission's wording

    change(editable, "persona.json", edit)
    task = load_task(editable)
    stock = _stock_phrases(task)
    assert "all good then" in stock and "no idea" in stock
    # Not: the words of a rule the author fixed, nor a single word.
    assert "yes book it" not in stock and "ok" not in stock
    # Not: the plain phrases that stand in where the author wrote none.
    change(editable, "persona.json", lambda data: data["phrases"].pop("closing"))
    assert not {"ok", "i already told you that"} & _stock_phrases(load_task(editable))


def test_check_says_when_closing_phrases_would_never_be_said(editable, capsys):
    from pale_user import cli

    assert cli.main(["check", str(editable)]) == 0
    assert "the phrases are never said" not in capsys.readouterr().out  # two sessions ask for a closing
    change(editable, "goals.json", lambda data: [s.pop("closing", None) for s in data["sessions"].values()])
    assert cli.main(["check", str(editable)]) == 0
    assert "persona.json has closing phrases, and no session in goals.json has 'closing: phrase'" in capsys.readouterr().out
