"""Conversations from before the task's first session. No model writes them:
they are the author's, and both sides start the task remembering them."""

import shutil

import pytest
import yaml

from pale_user import AgentEvent, FormatError, SimState, Simulator, load_task
from pale_user.roleplay import RolePlayer, memory

from test_roleplay import SAMPLE, ScriptedLLM, draft

PAST = {"schema": "pale.past/0.1", "conversations": [
    {"id": "february-budget", "at": "2026-02-20T19:05:00-08:00", "told": ["budget"], "messages": [
        {"user": "for dinners out, 50 a head, 60 at most"},
        {"assistant": "Noted: around 50 a person, never more than 60."}]},
    {"id": "march-check", "at": "2026-03-01T09:00:00-08:00", "messages": [{"assistant": "Anything for this week?"},
                                                                         {"user": "not yet"}]},
]}


@pytest.fixture
def root(tmp_path):
    target = tmp_path / "task"
    shutil.copytree(SAMPLE, target)
    return target


def with_past(root, past=PAST):
    (root / "context" / "past.yaml").write_text(yaml.safe_dump(past))
    return load_task(root)


def test_a_task_without_the_file_has_no_past(root):
    task = load_task(root)
    assert task.past == [] and task.order() == ["session-1", "session-2", "session-3"]


def test_past_conversations_are_read_and_come_before_the_sessions(root):
    task = with_past(root)
    assert [past.id for past in task.past] == ["february-budget", "march-check"]
    assert task.past[0].messages[0] == ("user", "for dinners out, 50 a head, 60 at most") and task.past[0].told == ("budget",)
    assert task.order()[:3] == ["february-budget", "march-check", "session-1"]
    assert task.at("february-budget") == "2026-02-20T19:05:00-08:00" and task.at("session-1").startswith("2026-03-05")
    assert task.at("nothing") is None


@pytest.mark.parametrize("change, problem", [
    (lambda c: c[0].update(at="2026-04-01T09:00:00-08:00"), "not before the task's first session"),
    (lambda c: c[0].update(at="2026-02-20"), "'at' needs a date and time with a UTC offset"),
    (lambda c: c[1].update(at="2026-01-01T09:00:00-08:00"), "earlier than the conversation listed before it"),
    (lambda c: c[0].update(told=["no-such-fact"]), "'no-such-fact', which is not a fact"),
    (lambda c: c[0].update(id="session-1"), "already that of a session"),
    (lambda c: c[0].update(messages=[]), "needs at least one message"),
    (lambda c: c[0].update(messages=[{"agent": "hello"}]), "each message is `user: text` or `assistant: text`"),
    (lambda c: c[0].update(mood="fine"), "unknown field 'mood'"),
])
def test_the_file_is_checked_when_the_task_loads(root, change, problem):
    past = yaml.safe_load(yaml.safe_dump(PAST))
    change(past["conversations"])
    with pytest.raises(FormatError) as failure:
        with_past(root, past)
    assert problem in str(failure.value)


def test_the_user_remembers_them_from_the_first_session_on(root):
    task = with_past(root)
    llm = ScriptedLLM([draft("6 of us", used=["party-size"])])
    simulator, state = Simulator(task, player=RolePlayer(llm)), SimState()
    simulator.start_session(state, "session-1")
    simulator.step(state, "session-1", AgentEvent(text="How many people should I book for?"))
    prompt = llm.calls[0]["user"]
    assert "[february-budget · Friday 20 February 2026, 19:05 · 13 days ago]" in prompt
    assert "you: for dinners out, 50 a head, 60 at most" in prompt
    assert "assistant: Noted: around 50 a person, never more than 60." in prompt
    assert "You told it: how much she wants to spend." in prompt
    assert prompt.index("[february-budget") < prompt.index("[march-check") < prompt.index("This conversation so far:")
    # Put in once, however often a session is started.
    simulator.start_session(state, "session-1")
    assert len(state.transcripts["february-budget"]) == 2 and state.ledger["february-budget"] == {"told": ["budget"]}


def test_what_was_told_then_counts_as_told_before(root):
    def refer(data):
        next(f for f in data["facts"] if f["id"] == "budget")["asked_again"] = "refer"

    path = root / "context" / "user" / "history.yaml"
    data = yaml.safe_load(path.read_text())
    refer(data)
    path.write_text(yaml.safe_dump(data))
    task = with_past(root)
    # Without a model: asked in the very first session for what was told in February, the user points back.
    simulator, state = Simulator(task), SimState()
    simulator.start_session(state, "session-1")
    result = simulator.step(state, "session-1", AgentEvent(text="What is your budget for the dinner?"))
    assert "already told you" in result.text.lower() and "50" not in result.text
    assert state.ledger["session-1"] == {"referred": ["budget"]}
    # The figure the user gave then is no secret given away when the user says it.
    assert "budget" in state.disclosed


def test_a_past_conversation_fades_like_any_other_when_forgetting_is_on(root):
    from pale_user.fading import BLURRED, Forgetting

    task = with_past(root)
    llm = ScriptedLLM(["You told it roughly what dinners may cost.", "You had nothing for it that week.",
                       draft("6 of us", used=["party-size"])])
    simulator, state = Simulator(task, player=RolePlayer(llm), forgetting=Forgetting(2, 30)), SimState()
    simulator.start_session(state, "session-1")
    result = simulator.step(state, "session-1", AgentEvent(text="How many people should I book for?"))
    assert result.log["faded"]["february-budget"] == {"stage": BLURRED, "text": "You told it roughly what dinners may cost."}
    assert "50 a head" not in llm.calls[-1]["user"] and "You told it roughly what dinners may cost." in llm.calls[-1]["user"]


def test_memory_is_shown_oldest_first_across_past_and_sessions(root):
    task = with_past(root)
    transcripts = {"february-budget": [{"role": "user", "text": "a"}], "session-1": [{"role": "user", "text": "b"}]}
    text = "\n".join(memory(task, "session-2", transcripts, {}, {}))
    assert text.index("[february-budget") < text.index("[session-1")


def test_a_past_conversation_may_say_where_it_was_and_that_only_the_user_has_it(root):
    past = {**PAST, "conversations": [{**PAST["conversations"][0], "source": "chat with an earlier assistant",
                                       "visibility": "user"}, PAST["conversations"][1]]}
    task = with_past(root, past)
    first, second = task.past
    assert (first.source, first.visibility) == ("chat with an earlier assistant", "user")
    assert (second.source, second.visibility) == (None, "both")
    # The user remembers both, whoever else may.
    state = SimState()
    Simulator(task)._recall_past(state)
    assert set(state.transcripts) >= {"february-budget", "march-check"}


def test_visibility_is_both_or_user(root):
    past = {**PAST, "conversations": [{**PAST["conversations"][0], "visibility": "agent"}]}
    with pytest.raises(FormatError) as failure:
        with_past(root, past)
    assert "visibility" in str(failure.value)
