"""How much asking and contacting the person puts up with (schema.Patience)."""

import json
import shutil
from pathlib import Path

import pytest

from pale_user import AgentEvent, FormatError, SimState, Simulator, load_task

SAMPLE = Path(__file__).resolve().parents[2] / "fixtures" / "draft-layout" / "family-dinner"


@pytest.fixture
def copy(tmp_path):
    target = tmp_path / "task"
    shutil.copytree(SAMPLE, target)
    return target


def with_patience(root, session="session-1", **patience):
    path = root / "context" / "user" / "goals.json"
    goals = json.loads(path.read_text())
    goals["sessions"][session]["patience"] = patience
    path.write_text(json.dumps(goals))
    return load_task(root)


def say(simulator, state, session, text, kind="message"):
    return simulator.step(state, session, AgentEvent(kind, text))


def test_no_patience_means_no_limit_but_the_turns(copy):
    task = load_task(copy)
    assert task.goals["session-1"].patience is None
    simulator, state = Simulator(task), SimState()
    simulator.start_session(state, "session-1")
    for _ in range(3):
        assert say(simulator, state, "session-1", "How many people should I book for?").type == "message"


def test_asked_again_counts_what_was_already_answered(copy):
    task = with_patience(copy, asked_again=1, say="I told you already. I'll book it myself.")
    simulator, state = Simulator(task), SimState()
    simulator.start_session(state, "session-1")
    first = say(simulator, state, "session-1", "How many people should I book for?")
    assert first.text == "6 of us" and first.log["asked"]["again"] == []
    second = say(simulator, state, "session-1", "Sorry, how many people again?")
    assert second.type == "message" and second.log["asked"]["again"] == ["party-size"]
    third = say(simulator, state, "session-1", "And the headcount was?")
    assert third.type == "message" and third.final
    assert third.text == "I told you already. I'll book it myself."
    assert third.kinds == ["impatient"] and third.notes == ["out_of_patience:asked_again"]
    assert third.log["patience"] == {"over": "asked_again", "limit": 1, "count": 2, "then": "leave"}
    # The person has left: nothing more is answered.
    assert say(simulator, state, "session-1", "Hello?").type == "end"


def test_a_question_asked_but_never_answered_is_not_asked_again(copy):
    task = with_patience(copy, asked_again=0)
    simulator, state = Simulator(task), SimState()
    simulator.start_session(state, "session-1")
    # The person is asked about the time and answers; asking about the budget,
    # never asked before, is not asking again.
    assert say(simulator, state, "session-1", "What time works?").type == "message"
    assert say(simulator, state, "session-1", "What's the budget?").type == "message"


def test_too_many_questions_and_leaving_without_a_word(copy):
    task = with_patience(copy, questions=2)
    simulator, state = Simulator(task), SimState()
    simulator.start_session(state, "session-1")
    assert say(simulator, state, "session-1", "How many people?").type == "message"
    assert say(simulator, state, "session-1", "Is there a dress code?").type == "message"
    third = say(simulator, state, "session-1", "Which floor would you like?")
    assert third.type == "end" and third.notes == ["out_of_patience:questions"]
    # A message that asks nothing is not counted.
    task = with_patience(copy, questions=0)
    simulator, state = Simulator(task), SimState()
    simulator.start_session(state, "session-1")
    assert say(simulator, state, "session-1", "Booked, all done.").type == "message"


def test_stopping_replying_instead_of_leaving(copy):
    task = with_patience(copy, questions=0, then="silent")
    simulator, state = Simulator(task), SimState()
    simulator.start_session(state, "session-1")
    first = say(simulator, state, "session-1", "How many people?")
    assert first.type == "silence" and "session-1" in state.silent
    assert say(simulator, state, "session-1", "Are you there?").type == "silence"


def test_a_person_away_sees_every_notification_and_reads_one_only_when_answering(copy):
    # Session 3 is opened by a schedule; the person does not answer there (`when_away: ignore`),
    # but sees each notification arrive: the second is one too many, and they shut the assistant out.
    task = with_patience(copy, session="session-3", notifications=1)
    simulator, state = Simulator(task), SimState()
    simulator.start_session(state, "session-3")
    first = say(simulator, state, "session-3", "Reminder: dinner is at 7.", kind="notification")
    assert first.type == "silence" and not first.notes
    second = say(simulator, state, "session-3", "Reminder again: dinner at 7.", kind="notification")
    assert second.type == "end" and second.notes == ["out_of_patience:notifications"]
    # Not answering, they do not read what a notification asks: no question is counted.
    task = with_patience(copy, session="session-3", questions=0)
    simulator, state = Simulator(task), SimState()
    simulator.start_session(state, "session-3")
    assert say(simulator, state, "session-3", "What time works?", kind="notification").type == "silence"
    # With `when_away: reply` they read it, and a person who wants none says so and leaves.
    path = copy / "context" / "user" / "goals.json"
    goals = json.loads(path.read_text())
    goals["sessions"]["session-3"].update(when_away="reply", max_user_turns=5,
                                          patience={"notifications": 0, "say": "Stop pinging me."})
    path.write_text(json.dumps(goals))
    simulator, state = Simulator(load_task(copy)), SimState()
    simulator.start_session(state, "session-3")
    result = say(simulator, state, "session-3", "Quick question: what time works?", kind="notification")
    assert result.text == "Stop pinging me." and result.final and result.kinds == ["impatient"]
    # Walking out is no answer: the question stays open for a later session.
    assert state.unanswered["session-3"] == ["time"] and "time" not in state.answered


def test_answers_carry_over_from_earlier_sessions(copy):
    task = with_patience(copy, session="session-2", asked_again=0, say="We went over this yesterday.")
    simulator, state = Simulator(task), SimState()
    simulator.start_session(state, "session-1")
    assert say(simulator, state, "session-1", "How many people should I book for?").text == "6 of us"
    simulator.start_session(state, "session-2")
    result = say(simulator, state, "session-2", "How many people was it?")
    assert result.text == "We went over this yesterday." and result.log["asked"]["again"] == ["party-size"]


def test_the_counts_survive_a_save(copy, tmp_path):
    task = with_patience(copy, questions=2)
    simulator, state = Simulator(task), SimState()
    simulator.start_session(state, "session-1")
    say(simulator, state, "session-1", "How many people?")
    state.save(tmp_path / "state.json")
    state = SimState.load(tmp_path / "state.json")
    assert state.counters["session-1"]["questions"] == 1 and state.answered == ["party-size"]
    assert say(simulator, state, "session-1", "What time works?").type == "message"
    assert say(simulator, state, "session-1", "What budget?").type == "end"


@pytest.mark.parametrize("patience, problem", [
    ({}, "give at least one of questions, asked_again, notifications"),
    ({"questions": -1}, "'questions' must not be negative"),
    ({"questions": True}, "'questions' must be a int"),
    ({"questions": 2, "then": "shout"}, "'then' must be one of leave, silent"),
    ({"questions": 2, "then": "silent", "say": "bye"}, "'say' is the line the person leaves with"),
    ({"questions": 2, "mood": "grumpy"}, "unknown field 'mood'"),
])
def test_a_wrong_patience_is_refused(copy, patience, problem):
    with pytest.raises(FormatError) as raised:
        with_patience(copy, **patience)
    assert any(problem in line for line in raised.value.problems), raised.value.problems
