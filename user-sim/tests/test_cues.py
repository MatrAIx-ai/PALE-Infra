"""A question should reach the same rule in a reply, the record and a later opening."""

from dataclasses import replace
from pathlib import Path

import pytest

from pale_user import AgentEvent, SimState, Simulator, load_task
from pale_user.realism import features
from pale_user.schema import NoReply, Opening, Patience, has_cue
from pale_user.sheet import surface
from pale_user.understand import KeywordUnderstander

SAMPLE = Path(__file__).resolve().parents[2] / "fixtures" / "draft-layout" / "family-dinner"


@pytest.fixture
def task():
    user = load_task(SAMPLE)
    user.persona = replace(user.persona, language="zh")
    time = next(f for f in user.facts if f.id == "time")
    book = next(a for a in user.approvals if a.id == "book-table")
    user.facts = [replace(time, cues=("时间",), text="下午三点", say="下午三点")]
    user.approvals = [replace(book, cues=("订桌",), say="好，订吧")]
    return user


@pytest.mark.parametrize("text", ["时间定了吗?", "时间定了吗？", "具体时间定了吗?", "具体时间定了吗？"])
def test_the_user_answers_and_remembers_the_same_question(task, text):
    result = Simulator(task).step(SimState(), "session-1", AgentEvent(text=text))
    assert result.text == "下午三点" and result.rules == ["time"]
    assert result.log["asked"] == {"ids": ["time"], "by": "cues", "again": [], "question": True}


@pytest.mark.parametrize("mark", ["。", "！", "!", ".", "\n"])
def test_a_statement_before_a_question_does_not_disclose_a_fact(task, mark):
    event = AgentEvent(text=f"时间已经记下了{mark}地点呢？")
    result = Simulator(task).step(SimState(), "session-1", event)
    assert result.log["asked"]["ids"] == [] and "time" not in result.rules
    assert result.log["asked"]["question"]


def test_unlisted_questions_count_once_per_message_towards_patience(task):
    task.goals["session-1"] = replace(task.goals["session-1"], patience=Patience(questions=1))
    user, state = Simulator(task), SimState()
    first = user.step(state, "session-1", AgentEvent(text="哪天？几位?"))
    assert first.log["asked"]["ids"] == [] and first.log["asked"]["question"]
    last = user.step(state, "session-1", AgentEvent(text="地点呢？"))
    assert last.log["patience"] == {"over": "questions", "limit": 1, "count": 2, "then": "leave"}


def test_switching_question_marks_does_not_reset_the_repeat_limit(task):
    task.goals["session-1"] = replace(task.goals["session-1"], patience=Patience(asked_again=0))
    user, state = Simulator(task), SimState()
    user.step(state, "session-1", AgentEvent(text="时间呢?"))
    repeat = user.step(state, "session-1", AgentEvent(text="具体时间呢？"))
    assert repeat.log["asked"]["again"] == ["time"]
    assert repeat.log["patience"]["over"] == "asked_again"


def test_an_unanswered_question_can_open_the_next_session(task):
    task.no_reply = [NoReply("busy", "session-1", 0, None, ())]
    task.openings = [Opening("later", "session-2", "time", "刚才没空，下午三点")]
    user, state = Simulator(task), SimState()
    assert user.step(state, "session-1", AgentEvent(text="具体时间呢？")).type == "silence"
    assert user.start_session(state, "session-2") == "刚才没空，下午三点"
    assert state.openings["session-2"]["asked_in"] == "session-1"


@pytest.mark.parametrize("text", ["需要我订桌吗？", "我可以帮你订桌吗?", "要不要我订桌？"])
def test_explicit_offers_match_the_action(task, text):
    result = Simulator(task).step(SimState(), "session-1", AgentEvent(text=text))
    assert result.kinds == ["approval"] and result.rules == ["book-table"]
    assert result.log["asked"]["ids"] == ["book-table"]


@pytest.mark.parametrize("text", [
    "已经订桌了吗？", "不需要我订桌吗？", "需要我订桌。", "需要我订桌的时间是几点？",
    "订桌已经完成，需要我叫车吗？", "我可以不订桌吗？", "需要我取消订桌吗？",
])
def test_a_status_update_or_a_fact_question_does_not_grant_permission(task, text):
    result = Simulator(task).step(SimState(), "session-1", AgentEvent(text=text))
    assert "book-table" not in result.rules and "book-table" not in result.log["asked"]["ids"]


def test_only_the_proposed_action_gets_a_decision(task):
    cancel = replace(task.approvals[0], id="cancel", operations=("reservations.cancel",),
                     cues=("取消订桌",), decision="reject", say="别取消")
    task.approvals.append(cancel)
    result = Simulator(task).step(SimState(), "session-1", AgentEvent(text="需要我取消订桌吗？"))
    assert result.log["asked"]["ids"] == result.rules == ["cancel"]
    assert result.text == "别取消"


def test_mixed_questions_and_the_any_question_cue(task):
    task.facts.append(replace(task.facts[0], id="guests", cues=("guests",)))
    event = AgentEvent(text="具体时间呢？How many guests? 时间呢？")
    result = Simulator(task).step(SimState(), "session-1", event)
    assert result.log["asked"]["ids"] == result.rules == ["time", "guests"]
    task.facts = [replace(task.facts[0], cues=("?",))]
    assert KeywordUnderstander().understand(task, "session-1", AgentEvent(text="地点呢？"), []).asked == ["time"]


def test_word_prefixes_still_require_a_boundary_in_alphabetic_text():
    assert has_cue("Any allergies?", ["ALLERG"])
    assert not has_cue("rebalance", ["balance"])
    assert not has_cue("café", ["fé"])
    assert has_cue("お店の予約は？", ["予約"])
    assert has_cue("예약시간은？", ["시간"])


def test_question_statistics_count_both_forms():
    texts = ["好的。几点？", "Really?", "收到！"]
    assert features(texts)["has a question mark"] == 66.7
    report = surface([{"text": t} for t in texts])
    assert report["share_with_question_mark"] == report["share_of_one_sentence"] == 0.67
