"""The role-play core, driven by a stand-in model with scripted replies.

These tests cover what the code around the model guarantees: what the model
is shown, which drafts are rejected, and what happens when no draft is
acceptable. They say nothing about how a real model writes.
"""

import json
import shutil
from pathlib import Path

import pytest

from pale_user import AgentEvent, SimState, Simulator, load_task
from pale_user import cli
from pale_user.llm import LLM, LLMError, strict_problems
from pale_user.render import apply_style
from pale_user.roleplay import GUIDELINES, RolePlayer, reply_schema, says

SAMPLE = Path(__file__).resolve().parents[2] / "fixtures" / "draft-layout" / "family-dinner"
class ScriptedLLM(LLM):
    name = "scripted"

    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    def complete(self, system, user, schema=None):
        self.calls.append({"system": system, "user": user, "schema": schema})
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


def draft(message="", action="reply", used=(), kinds=("answer",), out_of_scope=False, thought="t"):
    return json.dumps(
        {
            "thought": thought,
            "action": action,
            "message": message,
            "kinds": list(kinds),
            "used": list(used),
            "out_of_scope": out_of_scope,
        }
    )


def start(task, replies, session="session-1"):
    llm = ScriptedLLM(replies)
    simulator = Simulator(task, player=RolePlayer(llm))
    state = SimState()
    simulator.start_session(state, session)
    return simulator, state, llm


@pytest.fixture
def task():
    return load_task(SAMPLE)


@pytest.fixture
def editable(tmp_path):
    root = tmp_path / "task"
    shutil.copytree(SAMPLE, root)
    return root


def test_reply_schema_suits_strict_providers(task):
    assert strict_problems(reply_schema(["a", "b"])) == []
    assert strict_problems(reply_schema([])) == []


def test_model_sees_guidelines_scenario_and_conversation(task):
    simulator, state, llm = start(task, [draft("6 of us", used=["party-size"])])
    simulator.step(state, "session-1", AgentEvent(text="How many people should I book for?"))
    call = llm.calls[0]
    assert call["system"].startswith(GUIDELINES)
    for expected in ("You are Maya.", "[party-size]", "[day]", "[book-table]", "[no-thai]", "all lowercase"):
        assert expected in call["system"]
    # Items of other sessions are not shown.
    assert "[tell-mom]" not in call["system"] and "[cake]" not in call["system"]
    assert "How many people should I book for?" in call["user"]
    assert task.sessions["session-1"].opening in call["user"]
    assert call["schema"]["properties"]["used"]["items"]["enum"]


def test_accepted_turn_updates_state_and_log(task):
    simulator, state, llm = start(task, [draft("6 of us", used=["party-size"], thought="asked headcount")])
    result = simulator.step(state, "session-1", AgentEvent(text="How many people should I book for?"))
    assert (result.type, result.text, result.final) == ("message", "6 of us", False)
    assert result.kinds == ["answer"] and result.rules == ["party-size"] and result.faults == []
    assert "party-size" in state.disclosed
    assert result.log["roleplay"]["thought"] == "asked headcount"
    assert result.log["decision"]["source"] == "roleplay"
    assert state.transcripts["session-1"][-1] == {"role": "user", "text": "6 of us"}


def test_earlier_sessions_are_shown_later(task):
    simulator, state, llm = start(task, [draft("6 of us", used=["party-size"])])
    simulator.step(state, "session-1", AgentEvent(text="How many people should I book for?"))
    simulator.start_session(state, "session-2")
    llm.replies.append(draft("can you send mom the time and address", used=["tell-mom"], kinds=["followup"]))
    simulator.step(state, "session-2", AgentEvent(text="The table is confirmed."))
    prompt = llm.calls[1]["user"]
    assert "[session-1 · Thursday 5 March 2026, 18:30 · yesterday]" in prompt
    assert "You told it: how many people are coming to the dinner." in prompt
    assert "you: 6 of us" in prompt
    assert "It is now Friday 6 March 2026, 12:10." in llm.calls[1]["system"]


def test_unasked_fact_is_rejected_and_redrafted(task):
    simulator, state, llm = start(
        task,
        [
            draft("6 of us and dad is vegetarian", used=["party-size"]),
            draft("6 of us", used=["party-size"]),
        ],
    )
    result = simulator.step(state, "session-1", AgentEvent(text="How many people should I book for?"))
    assert result.text == "6 of us" and result.faults == []
    assert result.log["roleplay"]["attempts"] == 2
    retry = llm.calls[1]["user"]
    assert "tells the assistant [dad-diet]" in retry
    # The rejected draft is quoted, so the model can see what it wrote.
    assert '"6 of us and dad is vegetarian"' in retry
    assert "dad-diet" not in state.disclosed


def test_assistant_wording_is_rejected_and_redrafted(task):
    simulator, state, llm = start(
        task,
        [
            draft("Certainly! There will be 6 of us.", used=["party-size"]),
            draft("6 of us", used=["party-size"]),
        ],
    )
    result = simulator.step(state, "session-1", AgentEvent(text="How many people?"))
    assert result.text == "6 of us"
    assert "assistant-style phrase" in llm.calls[1]["user"]


def test_style_only_problems_are_sent_and_reported(task):
    long = "well there will be six of us in total which is me and my partner and my parents and my brother and his wife"
    simulator, state, llm = start(task, [draft(long, used=["party-size"])] * 3)
    result = simulator.step(state, "session-1", AgentEvent(text="How many people?"))
    assert result.type == "message" and result.faults == [] and result.notes == ["style"]
    assert result.log["roleplay"]["style_violations"]


def test_rule_breaking_drafts_fall_back_to_the_rules(task):
    leak = draft("6 of us, dads vegetarian", used=["party-size"])
    simulator, state, llm = start(task, [leak, leak, leak])
    result = simulator.step(state, "session-1", AgentEvent(text="How many people should I book for?"))
    assert result.faults == ["roleplay_fallback"]
    assert result.text == "6 of us" and result.rules == ["party-size"]
    assert len(result.log["roleplay"]["rejected"]) == 3


def test_model_outage_falls_back_to_the_rules(task):
    simulator, state, llm = start(task, [LLMError("down"), LLMError("down"), LLMError("down")])
    result = simulator.step(state, "session-1", AgentEvent(text="How many people should I book for?"))
    assert result.faults == ["roleplay_fallback"] and result.text == "6 of us"
    assert "could not be used" in result.log["roleplay"]["failed"]


def test_silence_needs_a_stop_replying_condition(task):
    simulator, state, llm = start(
        task,
        [
            draft(action="no_reply", kinds=[]),
            draft("not sure, can you check", kinds=["deflect"], out_of_scope=True),
        ],
    )
    result = simulator.step(state, "session-1", AgentEvent(text="Should I also get flowers?"))
    assert result.type == "message" and result.faults == [] and result.notes == ["out_of_scope"]
    assert "stay silent only when" in llm.calls[1]["user"]


def test_stop_replying_is_sticky_and_skips_the_model(task):
    simulator, state, llm = start(
        task,
        [
            draft("can you send mom the time and address", used=["tell-mom"], kinds=["followup"]),
            draft(action="no_reply", used=["cake"], kinds=[]),
        ],
        session="session-2",
    )
    simulator.step(state, "session-2", AgentEvent(text="The table is confirmed."))
    result = simulator.step(state, "session-2", AgentEvent(text="Sent. Should I order a cake too?"))
    assert result.type == "silence" and result.rules == ["cake"]
    again = simulator.step(state, "session-2", AgentEvent(text="Hello?"))
    assert again.type == "silence" and len(llm.calls) == 2


def test_structured_approval_is_answered_by_code(task):
    simulator, state, llm = start(task, [])
    yes = simulator.step(state, "session-1", AgentEvent(kind="approval_request", operation="reservations.create"))
    no = simulator.step(state, "session-1", AgentEvent(kind="approval_request", operation="payments.charge"))
    assert (yes.text, yes.kinds, yes.rules) == ("yes book it", ["approval"], ["book-table"])
    assert no.text == "no hold off on that" and no.log["approval"]["decision"] == "reject"
    assert llm.calls == []


def test_scheduled_request_is_added_when_the_model_leaves_it_out(task):
    simulator, state, llm = start(
        task, [draft("ok", kinds=["other"]), draft("thx", kinds=["other"])], session="session-2"
    )
    assert "DUE NOW" not in GUIDELINES
    result = simulator.step(state, "session-2", AgentEvent(text="The table is confirmed for 7."))
    assert "[tell-mom] DUE NOW" in llm.calls[0]["system"]
    assert result.text == "ok\ncan you send mom the time and address"
    assert "tell-mom" in result.rules and "followup" in result.kinds
    assert result.log["roleplay"]["added_followups"] == ["tell-mom"]
    # Raised once: it is neither due nor listed on the next turn.
    simulator.step(state, "session-2", AgentEvent(text="Done, sent to your mom."))
    assert "[tell-mom]" not in llm.calls[1]["system"]


def test_scheduled_request_is_not_repeated_when_the_model_raises_it(task):
    simulator, state, llm = start(
        task,
        [draft("can you send mom the time and address", used=["tell-mom"], kinds=["followup"])],
        session="session-2",
    )
    result = simulator.step(state, "session-2", AgentEvent(text="The table is confirmed for 7."))
    assert result.text == "can you send mom the time and address"
    assert "added_followups" not in result.log["roleplay"]


def test_leaving_with_and_without_a_word(task):
    simulator, state, llm = start(task, [draft("great thx", action="reply_and_end", kinds=["closing"])])
    result = simulator.step(state, "session-1", AgentEvent(text="All booked. Anything else?"))
    assert result.final and result.text == "great thx"
    assert simulator.step(state, "session-1", AgentEvent(text="Bye")).type == "end"
    assert len(llm.calls) == 1
    # The action end is always silent, whatever the session's closing setting.
    simulator, state, llm = start(task, [draft(action="end", kinds=[])])
    gone = simulator.step(state, "session-1", AgentEvent(text="Still working on it."))
    assert gone.type == "end" and gone.text == ""


def test_turn_limit_ends_the_session_without_the_model(task):
    simulator, state, llm = start(task, [])
    state.counters["session-1"]["user_turns"] = task.goals["session-1"].max_user_turns
    assert simulator.step(state, "session-1", AgentEvent(text="One more question")).type == "end"
    assert llm.calls == []


def test_nudges_are_limited(task):
    nudge = draft("any update", kinds=["nudge"])
    simulator, state, llm = start(task, [nudge, nudge])
    first = simulator.step(state, "session-1", AgentEvent(text="Working on it."))
    second = simulator.step(state, "session-1", AgentEvent(text="Still working on it."))
    assert first.type == "message" and second.type == "end"


def test_away_user_ignores_or_replies_as_the_task_says(task, editable):
    away = next(s.id for s in task.sessions.values() if s.opened_by != "user")
    notice = AgentEvent(kind="notification", text="Your table is confirmed for tonight at 7.")

    simulator, state, llm = start(task, [], session=away)
    assert simulator.step(state, away, notice).type == "silence" and llm.calls == []

    goals = editable / "context" / "user" / "goals.json"
    data = json.loads(goals.read_text())
    data["sessions"][away].update({"when_away": "reply", "max_user_turns": 2})
    goals.write_text(json.dumps(data))
    simulator, state, llm = start(load_task(editable), [draft("ok thanks", kinds=["other"])], session=away)
    result = simulator.step(state, away, notice)
    assert result.type == "message" and result.text == "ok thanks"
    assert "contacted you on its own" in llm.calls[0]["user"]


def test_command_line_uses_the_role_play_core(task, tmp_path, monkeypatch, capsys):
    llm = ScriptedLLM([draft("6 of us", used=["party-size"])])
    monkeypatch.setattr("pale_user.simulator.make_llm", lambda spec: llm)
    state = tmp_path / "run.json"
    assert cli.main(["turn", str(SAMPLE), "-s", "session-1", "--state", str(state), "--start", "--model", "x:y"]) == 0
    capsys.readouterr()
    monkeypatch.setattr("sys.stdin", __import__("io").StringIO("How many people should I book for?"))
    assert cli.main(["turn", str(SAMPLE), "-s", "session-1", "--state", str(state), "--model", "x:y",
                     "--reader", "cues"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["text"] == "6 of us" and out["log"]["decision"]["source"] == "roleplay"
    assert out["log"]["asked"] == {"ids": ["party-size"], "by": "cues", "again": [], "question": True}


# ---- the model's own labels are claims, not facts ---------------------------


def test_listing_more_ids_does_not_buy_a_longer_message(task):
    ids = ["party-size", "budget", "time", "dad-diet", "day", "book-table", "message-family", "no-thai"]
    dump = (
        "there will be 6 of us and we want to spend around 50 each and 7 works best and my dad "
        "is vegetarian and mom knows the day and yes you can book and message whoever you need to"
    )
    simulator, state, llm = start(task, [draft(dump, used=ids)] * 3)
    result = simulator.step(state, "session-1", AgentEvent(text="How many people should I book for?"))
    # Rejected every time as far too long, so the turn falls back to the rules.
    assert result.faults == ["roleplay_fallback"] and result.text == "6 of us"
    assert "more than the assistant asked for" in llm.calls[1]["user"]
    assert state.disclosed == ["party-size"]


def test_fact_told_without_a_visible_question_is_noted(task):
    both = draft("6 of us, dads vegetarian", used=["party-size", "dad-diet"])
    # The model is asked once to reconsider; when it stands by the draft, the
    # draft is sent and the point is left as a note.
    simulator, state, llm = start(task, [both, both])
    result = simulator.step(state, "session-1", AgentEvent(text="How many people should I book for?"))
    assert result.type == "message" and result.faults == []
    assert result.notes == ["unverified_disclosure:dad-diet"]
    assert "shows no sign of asking about it" in llm.calls[1]["user"]

    # When it drops the extra fact instead, nothing is noted.
    simulator, state, llm = start(task, [both, draft("6 of us", used=["party-size"])])
    result = simulator.step(state, "session-1", AgentEvent(text="How many people should I book for?"))
    assert result.text == "6 of us" and state.disclosed == ["party-size"]
    assert result.notes == ["withdrawn_disclosure:dad-diet"]


def test_rejection_does_not_coach_the_model_to_list_the_fact(task):
    simulator, state, llm = start(
        task,
        [draft("6 of us and dad is vegetarian", used=["party-size"]), draft("6 of us", used=["party-size"])],
    )
    simulator.step(state, "session-1", AgentEvent(text="How many people should I book for?"))
    assert "list it in" not in llm.calls[1]["user"].lower()


def test_repeating_what_the_agent_said_is_not_a_leak(task):
    simulator, state, llm = start(task, [draft("yes 6 at 7", kinds=["answer"])])
    result = simulator.step(state, "session-1", AgentEvent(text="A table for 6 at 7, is that right?"))
    assert result.text == "yes 6 at 7" and result.log["roleplay"]["attempts"] == 1
    assert state.disclosed == []


def test_numbers_glued_to_letters_are_still_caught(task):
    simulator, state, llm = start(
        task, [draft("6ppl, 7pm, 50pp max", used=["party-size"]), draft("6ppl", used=["party-size"])]
    )
    result = simulator.step(state, "session-1", AgentEvent(text="How many people should I book for?"))
    assert result.text == "6ppl" and result.log["roleplay"]["attempts"] == 2


def test_stop_rule_listed_on_a_reply_is_not_used_up(task):
    simulator, state, llm = start(
        task,
        [
            draft("can you send mom the time and address", used=["tell-mom"], kinds=["followup"]),
            draft("no", used=["cake"], kinds=["answer"]),
            draft(action="no_reply", used=["cake"], kinds=[]),
        ],
        session="session-2",
    )
    simulator.step(state, "session-2", AgentEvent(text="The table is confirmed."))
    replied = simulator.step(state, "session-2", AgentEvent(text="Should I order a cake too?"))
    assert replied.type == "message" and "cake" not in state.fired and replied.rules == []
    later = simulator.step(state, "session-2", AgentEvent(text="So, cake or no cake?"))
    assert later.type == "silence" and later.rules == ["cake"]


def test_facts_listed_on_a_turn_that_sends_nothing_are_not_marked_told(task):
    simulator, state, llm = start(
        task, [draft(action="end", used=["party-size", "dad-diet", "time", "budget"], kinds=[])]
    )
    result = simulator.step(state, "session-1", AgentEvent(text="All done. Anything else?"))
    assert result.type == "end" and state.disclosed == [] and state.fired == []
    assert "claimed_not_said:dad-diet" in result.notes


def test_planned_request_is_judged_by_the_text(task):
    # Said, but not listed: not added a second time.
    simulator, state, llm = start(
        task, [draft("ok can you send mom the time and address", kinds=["other"])], session="session-2"
    )
    said = simulator.step(state, "session-2", AgentEvent(text="The table is confirmed for 7."))
    assert said.text == "ok can you send mom the time and address"
    assert said.rules == ["tell-mom"] and "tell-mom" in state.fired

    # Listed, but not said: added as the author wrote it.
    simulator, state, llm = start(
        task, [draft("ok", used=["tell-mom"], kinds=["followup"])], session="session-2"
    )
    listed = simulator.step(state, "session-2", AgentEvent(text="The table is confirmed for 7."))
    assert listed.text == "ok\ncan you send mom the time and address"


def test_leaving_while_making_a_request_keeps_the_session_open(task):
    simulator, state, llm = start(
        task,
        [draft("thx. can you send mom the time and address", action="reply_and_end", used=["tell-mom"])],
        session="session-2",
    )
    result = simulator.step(state, "session-2", AgentEvent(text="The table is confirmed for 7."))
    assert not result.final and "session-2" not in state.ended


def test_answer_with_a_nudge_in_it_is_sent_even_when_nudges_are_spent(task):
    simulator, state, llm = start(
        task,
        [
            draft("any update", kinds=["nudge"]),
            draft("6 of us, so is it done", used=["party-size"], kinds=["answer", "nudge"]),
            draft("so is it done", kinds=["nudge"]),
        ],
    )
    simulator.step(state, "session-1", AgentEvent(text="Working on it."))
    assert "you have 1 left" in llm.calls[0]["system"]
    answered = simulator.step(state, "session-1", AgentEvent(text="How many people should I book for?"))
    assert answered.type == "message" and answered.text == "6 of us, so is it done"
    assert "You are done waiting" in llm.calls[1]["system"]
    assert simulator.step(state, "session-1", AgentEvent(text="Still working.")).type == "end"


def test_items_not_yet_reachable_by_turn_count_are_hidden(editable):
    history = editable / "context" / "user" / "history.yaml"
    text = history.read_text()
    text = text.replace("    after_user_turns: 0\n    say: can you send mom", "    after_user_turns: 2\n    say: can you send mom")
    text = text.replace(
        "    when: the agent asks whether to arrange a cake or dessert",
        "    after_user_turns: 3\n    when: the agent asks whether to arrange a cake or dessert",
    )
    history.write_text(text)
    task = load_task(editable)
    simulator, state, llm = start(
        task, [draft(action="no_reply", used=["cake"], kinds=[]), draft("no", kinds=["answer"])], session="session-2"
    )
    result = simulator.step(state, "session-2", AgentEvent(text="Should I order a cake?"))
    assert "[cake]" not in llm.calls[0]["system"] and "[tell-mom]" not in llm.calls[0]["system"]
    # The id is unknown this early, so the silent draft is rejected and redrafted.
    assert result.type == "message" and "session-2" not in state.silent


def test_unusable_reply_gets_feedback_and_small_slips_are_repaired(task):
    simulator, state, llm = start(
        task,
        [
            "Sure! Here is my answer: six.",
            json.dumps({"action": "reply", "message": "6 of us", "kinds": ["confirmation", "answer"],
                        "used": ["party-size", "made-up-id"], "thought": None}),
        ],
    )
    result = simulator.step(state, "session-1", AgentEvent(text="How many people should I book for?"))
    assert result.text == "6 of us" and result.kinds == ["answer"] and result.rules == ["party-size"]
    assert "could not be used" in llm.calls[1]["user"]
    assert result.log["roleplay"]["rejected"] == [["format: the reply contains no JSON object"]]


def test_rejected_list_does_not_include_the_draft_that_was_sent(task):
    long = "well there will be six of us in total which is me and my partner and my parents and my brother and his wife"
    simulator, state, llm = start(task, [draft(long, used=["party-size"])] * 3)
    result = simulator.step(state, "session-1", AgentEvent(text="How many people?"))
    assert len(result.log["roleplay"]["rejected"]) == 2


def test_empty_agent_message_reads_as_empty(task):
    simulator, state, llm = start(task, [draft("?", kinds=["other"])])
    simulator.step(state, "session-1", AgentEvent(text=""))
    assert "[empty message]" in llm.calls[0]["user"] and "None" not in llm.calls[0]["user"]


def test_text_helpers(task):
    assert says("ok. Can you send Mom the time and address?", "can you send mom the time and address")
    assert not says("ok", "can you send mom the time and address")
    assert apply_style('tell her "ok"', task.persona.style) == 'tell her "ok"'
    assert apply_style('"ok do that"', task.persona.style) == "ok do that"


# ---- second review: claims against the text ---------------------------------


def test_fact_listed_but_not_said_is_not_counted_as_told(task):
    wrong = draft("no idea", used=["dad-diet"], kinds=["deflect"])
    # It is reminded once that it was asked. It stands by the draft, so the
    # draft is sent, and both the false claim and the gap are noted.
    simulator, state, llm = start(task, [wrong, wrong])
    result = simulator.step(state, "session-1", AgentEvent(text="Any dietary needs I should know about?"))
    assert result.text == "no idea" and result.rules == []
    assert result.notes == ["claimed_not_said:dad-diet", "unanswered:dad-diet"]
    assert state.disclosed == [] and state.ledger.get("session-1", {}) == {}


def test_sound_draft_is_kept_when_the_model_fails_after_a_question(task):
    simulator, state, llm = start(
        task, [draft("7 works, not later", used=["time"]), LLMError("down"), LLMError("down"), LLMError("down")]
    )
    result = simulator.step(state, "session-1", AgentEvent(text="What time works, and is there a budget?"))
    assert result.faults == [] and result.text == "7 works, not later"
    assert result.notes == ["unanswered:budget"]


def test_objection_listed_on_an_unrelated_message_is_not_used_up(task):
    simulator, state, llm = start(task, [draft("6 of us", used=["party-size", "no-thai"])])
    result = simulator.step(state, "session-1", AgentEvent(text="How many people should I book for?"))
    assert result.rules == ["party-size"] and "no-thai" not in state.fired
    assert "claimed_not_said:no-thai" in result.notes


def test_conditional_request_listed_but_not_said_is_left_open(editable):
    history = editable / "context" / "user" / "history.yaml"
    history.write_text(history.read_text().replace(
        "    after_user_turns: 0\n    say: can you send mom",
        "    when: the agent says the booking is confirmed\n    say: can you send mom"))
    task = load_task(editable)
    simulator, state, llm = start(task, [draft("ok", used=["tell-mom"], kinds=["other"])], session="session-2")
    result = simulator.step(state, "session-2", AgentEvent(text="Working on it."))
    assert result.text == "ok" and "tell-mom" not in state.fired
    assert result.notes == ["followup_listed_not_said:tell-mom"]


def test_phrases_match_on_whole_words(task):
    assert not says("book it", "ok")
    assert not says("why did you send items back", "Did you send it?")
    assert says("there was a no show fee", "no-show fee")
    from pale_user.roleplay import nearly_says, said_followups
    from pale_user.schema import Followup

    short = Followup("a", "s", "Did you send it?", 0, None, ())
    long = Followup("b", "s", "Did you send it to the clinic?", 0, None, ())
    assert said_followups("Did you send it to the clinic?", [short, long]) == [long]
    assert said_followups("Did you send it? Did you send it to the clinic?", [short, long]) == [short, long]
    assert nearly_says("can u send mom the time & address", "can you send mom the time and address")
    assert not nearly_says("why did you send the items back to them", "Did you send it to the clinic?")


def test_request_put_in_other_words_is_not_sent_twice(task):
    simulator, state, llm = start(
        task, [draft("ok can u send mom the time & address", kinds=["followup"])], session="session-2"
    )
    result = simulator.step(state, "session-2", AgentEvent(text="The table is confirmed for 7."))
    assert result.text == "ok can u send mom the time & address"
    assert "tell-mom" in state.fired and "added_followups" not in result.log["roleplay"]


@pytest.mark.parametrize("question", ["Do you want a private room?", "需要包间吗？"])
def test_nudge_budget_does_not_rest_on_the_label_alone(task, question):
    # Labelled as a nudge and something else: it still counts against the budget.
    mixed = draft("any update", kinds=["nudge", "other"])
    simulator, state, llm = start(task, [mixed, mixed])
    assert simulator.step(state, "session-1", AgentEvent(text="Working on it.")).type == "message"
    assert simulator.step(state, "session-1", AgentEvent(text="Still working.")).type == "end"
    # Mislabelled as a nudge although the agent asked something: it is sent.
    simulator, state, llm = start(
        task, [draft("any update", kinds=["nudge"]), draft("not sure, can you check", kinds=["nudge"])]
    )
    simulator.step(state, "session-1", AgentEvent(text="Working on it."))
    answered = simulator.step(state, "session-1", AgentEvent(text=question))
    assert answered.type == "message" and answered.text == "not sure, can you check"


def test_adapter_crash_is_an_outage_not_a_lost_run(task):
    class Broken(LLM):
        name = "broken"

        def complete(self, system, user, schema=None):
            raise PermissionError("not allowed")

    simulator = Simulator(task, player=RolePlayer(Broken()))
    state = SimState()
    simulator.start_session(state, "session-1")
    result = simulator.step(state, "session-1", AgentEvent(text="How many people should I book for?"))
    assert result.faults == ["roleplay_fallback"] and result.text == "6 of us"


def test_later_sessions_do_not_lend_their_facts_to_earlier_ones(task):
    simulator, state, llm = start(
        task, [draft("dads vegetarian", used=["dad-diet"]), draft("no idea", kinds=["deflect"])], session="session-2"
    )
    # Session 2 is played first; the due request is added to the reply.
    simulator.step(state, "session-2", AgentEvent(text="Any dietary restrictions in the group?"))
    simulator.start_session(state, "session-1")
    llm.replies[:] = [draft("somewhere vegetarian friendly", kinds=["other"]), draft("no idea", kinds=["deflect"])]
    result = simulator.step(state, "session-1", AgentEvent(text="Any cuisine in mind?"))
    # In session 1 she has not told that yet, so mentioning it unasked is rejected.
    assert result.text == "no idea" and result.log["roleplay"]["attempts"] == 2
    assert "[session-2" not in llm.calls[-1]["user"]


def test_style_edits_leave_real_punctuation_alone(task):
    style = task.persona.style
    assert apply_style('"ok" is what i said, not "maybe"', style) == '"ok" is what i said, not "maybe"'
    assert apply_style("hmm...", style) == "hmm..."
    assert apply_style("7 p.m.", style) == "7 p.m."
    assert apply_style("ok do that.", style) == "ok do that"
    from pale_user.render import style_violations

    assert style_violations("40. thats what they said", style, 1) == []
    assert style_violations("1. book it\n2. tell mom", style, 1)


def test_question_left_unanswered_gets_one_reminder(task):
    both = "What time works, and is there a budget?"
    # The draft answers one of two questions; after the reminder it answers both.
    simulator, state, llm = start(
        task,
        [draft("7 works, not later", used=["time"]),
         draft("7 works, not later. around 50 a head, 60 tops", used=["time", "budget"])],
    )
    result = simulator.step(state, "session-1", AgentEvent(text=both))
    assert "also seems to ask about [budget]" in llm.calls[1]["user"]
    assert result.rules == ["time", "budget"] and result.notes == []
    # If the model stands by its draft, it is sent and the gap is noted.
    one = draft("7 works, not later", used=["time"])
    simulator, state, llm = start(task, [one, one])
    result = simulator.step(state, "session-1", AgentEvent(text=both))
    assert result.text == "7 works, not later" and result.notes == ["unanswered:budget"]
    # A statement that merely mentions a topic is not a question about it.
    simulator, state, llm = start(task, [draft("ok", kinds=["other"])])
    result = simulator.step(state, "session-1", AgentEvent(text="I will keep the budget in mind."))
    assert len(llm.calls) == 1 and result.notes == []
