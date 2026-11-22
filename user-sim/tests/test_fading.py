"""A memory that fades with simulated time, when it is switched on.

A stand-in model with scripted replies writes what is left of a conversation;
nothing here says how a real model writes it.
"""

import json

import pytest

from pale_user import AgentEvent, SimState, Simulator, load_task
from pale_user.fading import BLURRED, CLEAR, FAINT, Forgetting, remembered
from pale_user.llm import LLMError
from pale_user.roleplay import RolePlayer, memory

from test_roleplay import SAMPLE, ScriptedLLM, draft

S1, S2, S3 = "2026-03-05T18:30:00-08:00", "2026-03-06T12:10:00-08:00", "2026-03-08T15:00:00-08:00"
TALK = [{"role": "user", "text": "book dinner, 50 a head at most"},
        {"role": "assistant", "text": "I booked Verde for Saturday at 7:15 pm, six people."}]
SOME = "You asked it to book a dinner at around fifty a head. It booked a place for Saturday evening."
LITTLE = "You had it book a family dinner, and it did."


@pytest.fixture
def task():
    return load_task(SAMPLE)


def test_the_stage_depends_only_on_the_simulated_time_that_has_passed():
    fading = Forgetting(clear_days=2, faint_days=30)
    assert fading.stage(S1, S1) == CLEAR and fading.stage(S1, S2) == CLEAR  # under a day
    assert fading.stage(S1, "2026-03-07T18:30:00-08:00") == BLURRED  # two days to the minute
    assert fading.stage(S1, "2026-04-03T18:30:00-08:00") == BLURRED  # twenty-nine days
    assert fading.stage(S1, "2026-04-04T18:30:00-08:00") == FAINT  # thirty
    assert fading.stage(S1, "2026-03-07T20:30:00-06:00") == BLURRED  # the same instant in another zone
    # A time that is missing leaves the conversation clear: nothing is forgotten on a guess.
    assert fading.stage(None, S2) == CLEAR and fading.stage(S1, None) == CLEAR
    assert Forgetting().to_dict() == {"clear_days": 2.0, "faint_days": 30.0}
    for wrong in ((5, 2), (-1, 3)):
        with pytest.raises(ValueError):
            Forgetting(*wrong)


def test_what_is_left_is_written_from_the_conversation_and_then_from_the_blurred_memory():
    llm = ScriptedLLM([f"  {SOME}\n", LITTLE])
    assert remembered(llm, BLURRED, TALK) == SOME
    assert "assistant: I booked Verde for Saturday at 7:15 pm" in llm.calls[0]["user"]
    assert "Round off the details" in llm.calls[0]["user"]
    assert remembered(llm, FAINT, TALK, SOME) == LITTLE
    # The faint memory is made from the blurred one: a detail that has gone cannot come back.
    asked = llm.calls[1]["user"]
    assert SOME in asked and "7:15" not in asked and "No figures, no times or dates" in asked
    with pytest.raises(ValueError):
        remembered(ScriptedLLM(["   "]), BLURRED, TALK)
    assert remembered(ScriptedLLM(["word " * 400]), FAINT, TALK, SOME).endswith(" ...")


def test_a_faded_conversation_is_shown_as_what_is_left_and_not_as_it_was(task):
    ledger = {"session-1": {"told": ["budget"]}}
    said = {"session-1": {"did": ["It said it booked Verde for Saturday at 7:15 pm."], "will": []}}
    seen = {"session-1": [{"kind": "arrival", "rule": None, "app": "mail", "at": S1, "text": "from mom: 7:15 it is"}]}
    whole = "\n".join(memory(task, "session-3", {"session-1": TALK}, ledger, {}, seen=seen, said=said))
    assert "assistant: I booked Verde for Saturday at 7:15 pm, six people." in whole
    assert "You remember no more" not in whole
    for stage, lead in ((BLURRED, "What you still remember of it: "), (FAINT, "All you still remember of it: ")):
        text = "\n".join(memory(task, "session-3", {"session-1": TALK}, ledger, {}, seen=seen, said=said,
                                fading={"session-1": {"stage": stage, "text": SOME}}))
        assert lead + SOME in text and "[session-1 · Thursday 5 March 2026, 18:30" in text
        # The words of the conversation, what was seen then and the list of what the assistant said are gone.
        assert "7:15" not in text and "Verde" not in text and "Seen in your own apps" not in text
        # The outline code keeps stays: what it was about, without the answer.
        assert "You told it: how much she wants to spend." in text
        assert "Asked for a detail that is not here, say that you don't remember exactly." in text
    # A stage of "clear", or no entry, changes nothing.
    assert "\n".join(memory(task, "session-3", {"session-1": TALK}, ledger, {}, seen=seen, said=said,
                            fading={"session-1": {"stage": CLEAR, "text": ""}})) == whole


def play(task, replies, forgetting=None):
    llm = ScriptedLLM(replies)
    return Simulator(task, player=RolePlayer(llm), forgetting=forgetting), SimState(), llm


def talk(simulator, state, session, text):
    simulator.start_session(state, session)
    return simulator.step(state, session, AgentEvent(text=text))


def test_switched_off_nothing_fades_and_no_model_is_asked_for_it(task):
    simulator, state, llm = play(task, [draft("6 of us", used=["party-size"]),
                                        draft("can you send mom the time and address", used=["tell-mom"], kinds=["followup"])])
    talk(simulator, state, "session-1", "How many people should I book for?")
    result = talk(simulator, state, "session-2", "The table is confirmed.")
    assert state.faded == {} and "faded" not in result.log and len(llm.calls) == 2
    assert "you: 6 of us" in llm.calls[1]["user"]


def test_switched_on_an_earlier_conversation_fades_as_time_passes_and_stays_as_it_was_written(task):
    # Sessions 1 and 2 are a day apart, 1 and 3 three days: clear, then blurred.
    simulator, state, llm = play(task, [draft("6 of us", used=["party-size"])], Forgetting(clear_days=2, faint_days=30))
    talk(simulator, state, "session-1", "How many people should I book for?")
    llm.replies += [draft("can you send mom the time and address", used=["tell-mom"], kinds=["followup"])]
    second = talk(simulator, state, "session-2", "The table is confirmed.")
    assert "faded" not in second.log and "you: 6 of us" in llm.calls[1]["user"]  # a day later it is still clear

    simulator.task.goals["session-3"] = simulator.task.goals["session-2"]  # a session in which the user answers
    simulator.task.sessions["session-3"] = simulator.task.sessions["session-3"].__class__(
        id="session-3", opened_by="user", at=S3, opening="any news")
    llm.replies += [SOME, draft("ok", kinds=["closing"])]
    third = talk(simulator, state, "session-3", "Nothing new since yesterday.")
    # Three days on, the first conversation is blurred; the second, two days on, is too.
    assert third.log["faded"]["session-1"] == {"stage": BLURRED, "text": SOME}
    assert state.faded["session-1"] == {BLURRED: SOME}
    prompt = llm.calls[-1]["user"]
    assert "What you still remember of it: " + SOME in prompt and "you: 6 of us" not in prompt
    # Asked again in the same session, it is not written a second time.
    before = len(llm.calls)
    llm.replies += [draft("ok", kinds=["closing"])]
    simulator.step(state, "session-3", AgentEvent(text="Still nothing."))
    assert len(llm.calls) == before + 1 and state.faded["session-1"] == {BLURRED: SOME}


def test_a_conversation_first_met_when_faint_still_passes_through_the_stage_between(task):
    simulator, state, llm = play(task, [], Forgetting(clear_days=0.5, faint_days=1))
    state.transcripts = {"session-1": list(TALK)}
    llm.replies += [SOME, LITTLE]
    found = simulator._fading(state, "session-3", S3)
    assert found == {"session-1": {"stage": FAINT, "text": LITTLE}}
    assert state.faded["session-1"] == {BLURRED: SOME, FAINT: LITTLE}
    assert SOME in llm.calls[1]["user"] and "7:15" not in llm.calls[1]["user"]
    assert simulator._fading(state, "session-3", S3) == found and len(llm.calls) == 2


def test_when_it_cannot_be_written_the_outline_is_all_that_is_left(task):
    simulator, state, llm = play(task, [LLMError("down")], Forgetting(clear_days=0, faint_days=30))
    state.transcripts = {"session-1": list(TALK)}
    assert simulator._fading(state, "session-2", S2) == {"session-1": {"stage": BLURRED, "text": ""}}
    text = "\n".join(memory(task, "session-2", state.transcripts, {"session-1": {"told": ["budget"]}}, {},
                            fading=simulator._fading(state, "session-2", S2)))
    assert "You told it: how much she wants to spend." in text and "still remember of it" not in text
    assert "7:15" not in text and len(llm.calls) == 1  # not tried again at every turn


def test_what_has_faded_survives_a_save(task, tmp_path):
    state = SimState(faded={"session-1": {BLURRED: SOME, FAINT: LITTLE}})
    state.save(tmp_path / "state.json")
    assert SimState.load(tmp_path / "state.json").faded == state.faded
    assert json.loads((tmp_path / "state.json").read_text())["faded"]["session-1"][FAINT] == LITTLE
