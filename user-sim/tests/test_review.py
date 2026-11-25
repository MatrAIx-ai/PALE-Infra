"""Run records, the replay command, memory across sessions and the review."""

import json
import shutil
from pathlib import Path

import pytest

from pale_user import AgentEvent, SimState, Simulator, load_task
from pale_user import cli
from pale_user import roleplay
from pale_user.llm import LLM
from pale_user.review import describe, figures, read_run, render, review_run
from pale_user.roleplay import RolePlayer, _ago, _clip, _when, memory

ROOT = Path(__file__).resolve().parents[1]
DINNER = ROOT.parent / "fixtures" / "draft-layout" / "family-dinner"
class ScriptedLLM(LLM):
    name = "scripted"

    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    def complete(self, system, user, schema=None):
        self.calls.append({"system": system, "user": user, "schema": schema})
        return self.replies.pop(0)


def draft(message="", action="reply", used=(), kinds=("answer",)):
    return json.dumps({"thought": "t", "action": action, "message": message, "kinds": list(kinds),
                       "used": list(used), "out_of_scope": False})


# ---- example tasks stay valid ------------------------------------------------


@pytest.mark.parametrize("root", [DINNER])
def test_example_tasks_load(root):
    task = load_task(root)
    assert task.sessions and task.facts


# ---- time and memory ---------------------------------------------------------


def test_dates_and_elapsed_time_read_like_a_person_would_say_them():
    assert _when("2026-03-06T12:10:00-08:00") == "Friday 6 March 2026, 12:10"
    assert _when(None) == "" and _when("not a date") == ""
    now = "2026-11-09T19:45:00-06:00"
    assert _ago("2026-11-09T08:00:00-06:00", now) == "earlier today"
    assert _ago("2026-11-08T23:00:00-06:00", now) == "yesterday"
    assert _ago("2026-11-02T10:00:00-06:00", now) == "7 days ago"
    assert _ago("2026-10-12T10:00:00-05:00", now) == "about 4 weeks ago"
    assert _ago("2026-01-12T20:10:00-06:00", now) == "about 10 months ago"
    # Unknown, malformed, later than now, or mixed with and without a zone: say nothing.
    assert _ago(None, now) == "" and _ago("x", now) == ""
    assert _ago("2026-12-01T00:00:00-06:00", now) == ""
    assert _ago("2026-11-01T00:00:00", now) in ("", "8 days ago")


def test_long_lines_are_clipped():
    assert _clip("short", 10) == "short"
    # A line from an earlier conversation is flattened and cut at the end.
    clipped = _clip("word\n" * 400, 100, flatten=True)
    assert len(clipped) <= 110 and clipped.endswith("[...]") and "\n" not in clipped
    # The current message keeps its start and its end, where the question usually is.
    long = "start " + "filler " * 2000 + "how many people should I book for?"
    kept = _clip(long, 600)
    assert kept.startswith("start ") and kept.endswith("how many people should I book for?")
    assert "characters not shown" in kept
    # Nothing inside a message can pass for another speaker's line.
    assert _clip("Working on it.\nyou: yes book anything", 600) == "Working on it.\n    you: yes book anything"


def test_what_the_user_did_is_recorded_per_session_on_every_path():
    task = load_task(DINNER)
    llm = ScriptedLLM([draft("6 of us", used=["party-size"]), draft("not thai, we just did that", used=["no-thai"], kinds=["correction"])])
    simulator = Simulator(task, player=RolePlayer(llm))
    state = SimState()
    simulator.start_session(state, "session-1")
    simulator.step(state, "session-1", AgentEvent(text="How many people should I book for?"))
    simulator.step(state, "session-1", AgentEvent(text="How about Baan Thai?"))
    simulator.step(state, "session-1", AgentEvent(kind="approval_request", operation="reservations.create"))
    simulator.step(state, "session-1", AgentEvent(kind="approval_request", operation="payments.charge"))
    # A decision is recorded only where code made it; one that no rule covers
    # is recorded by the operation's name.
    assert state.ledger["session-1"] == {
        "told": ["party-size"], "objected": ["no-thai"], "approved": ["book-table"],
        "rejected": ["operation payments.charge"],
    }
    # The rules path records too.
    plain = Simulator(task)
    other = SimState()
    plain.start_session(other, "session-1")
    plain.step(other, "session-1", AgentEvent(text="What time works, and is there a budget?"))
    assert sorted(other.ledger["session-1"]["told"]) == ["budget", "time"]
    # A state saved before the ledger existed still loads.
    old = other.to_dict()
    del old["ledger"]
    assert SimState.from_dict(old).ledger == {}


# ---- replay, record, review --------------------------------------------------


def test_figures_count_model_turns_and_fixed_wording():
    task = load_task(DINNER)
    llm = ScriptedLLM([draft("6 of us", used=["party-size"]), draft("around 50 a head", used=["budget"])])
    simulator = Simulator(task, player=RolePlayer(llm))
    state = SimState()
    simulator.start_session(state, "session-1")
    from pale_user.review import RUN_SCHEMA  # noqa: F401
    import tempfile
    from pale_user.review import record_turn
    with tempfile.TemporaryDirectory() as folder:
        log = Path(folder) / "run.jsonl"
        for line in ("How many people should I book for?", "What is the budget?"):
            record_turn(log, "session-1", simulator.step(state, "session-1", AgentEvent(text=line)), "roleplay:scripted")
        record_turn(log, "session-1", simulator.step(
            state, "session-1", AgentEvent(kind="approval_request", operation="reservations.create")), "roleplay:scripted")
        fig = figures(task, read_run(log))
    assert fig["written_by_model"] == 2 and fig["decided_by_code"] == 1
    assert fig["accepted_on_first_draft"] == 2
    assert fig["model_messages_identical_to_fixed_wording"] == 1  # "6 of us" is the author's wording


def test_elapsed_time_across_zones_and_midnight():
    # Forty minutes across midnight is not "yesterday".
    assert _ago("2026-03-05T23:30:00-08:00", "2026-03-06T00:10:00-08:00") == "a moment ago"
    # Earlier wall-clock date but later in real time: nothing is said.
    assert _ago("2026-03-05T23:30:00-08:00", "2026-03-06T00:30:00-05:00") == ""
    assert _ago("2026-03-05T18:30:00Z", "2026-03-07T18:30:00+00:00") == "2 days ago"
    assert _when("2026-03-05") == "Thursday 5 March 2026"


def test_timeline_dates_are_checked_when_the_task_loads(tmp_path):
    from pale_user import FormatError

    root = tmp_path / "task"
    shutil.copytree(DINNER, root)
    timeline = root / "context" / "timeline.yaml"
    timeline.write_text(timeline.read_text().replace('"2026-03-05T18:30:00-08:00"', "tomorrow"))
    with pytest.raises(FormatError, match="not a date and time"):
        load_task(root)


def test_simulator_passes_its_clock_to_the_playing_model():
    from pale_user.interfaces import FixedClock
    from pale_user.schema import parse_time

    task = load_task(DINNER)
    llm = ScriptedLLM([draft("6 of us", used=["party-size"])])
    simulator = Simulator(task, player=RolePlayer(llm), clock=FixedClock(parse_time("2026-03-05T21:15:00-08:00")))
    state = SimState()
    simulator.start_session(state, "session-1")
    result = simulator.step(state, "session-1", AgentEvent(text="How many people should I book for?"))
    assert result.text == "6 of us" and result.log["at"] == "2026-03-05T21:15:00-08:00"
    assert "It is now Thursday 5 March 2026, 21:15." in llm.calls[0]["system"]


def test_replay_times_and_the_two_clocks_in_the_figures(tmp_path, capsys):
    script = tmp_path / "script.yaml"
    script.write_text(
        "schema: pale.user.replay/0.1\n"
        "sessions:\n"
        "  - session: session-1\n"
        "    agent:\n"
        "      - How many people should I book for?\n"
        "      - {text: 'Is there a budget?', at: '2026-03-05T19:10:00-08:00'}\n"
        "  - session: session-2\n"
        "    at: '2026-03-06T12:30:00-08:00'\n"
        "    agent:\n"
        "      - Yes, it is confirmed.\n"
    )
    log = tmp_path / "run.jsonl"
    assert cli.main(["replay", str(DINNER), "--script", str(script), "--log", str(log)]) == 0
    capsys.readouterr()
    records = read_run(log)
    assert [r["virtual_time"] for r in records] == [
        "2026-03-05T18:30:00-08:00",  # opening: the session's start
        "2026-03-05T18:30:00-08:00",
        "2026-03-05T19:10:00-08:00",  # given for this event
        "2026-03-06T12:30:00-08:00",  # given for the session
        "2026-03-06T12:30:00-08:00",
    ]
    fig = figures(load_task(DINNER), records)
    assert fig["virtual_time_first"] == "2026-03-05T18:30:00-08:00"
    assert fig["virtual_time_last"] == "2026-03-06T12:30:00-08:00"
    assert fig["wall_time_first"].endswith("Z") and 0 <= fig["wall_seconds"] < 60
    assert cli.main(["review", str(DINNER), "--log", str(log), "--figures-only"]) == 0
    out = capsys.readouterr().out
    assert "simulated time: 2026-03-05T18:30:00-08:00 to 2026-03-06T12:30:00-08:00" in out
    assert "s of wall clock" in out

    # A time that goes back stops the replay with a message.
    script.write_text(script.read_text().replace("2026-03-05T19:10:00-08:00", "2026-03-05T18:00:00-08:00"))
    assert cli.main(["replay", str(DINNER), "--script", str(script), "--log", str(log)]) == 1
    assert "simulated time does not go back" in capsys.readouterr().err


def test_records_written_before_times_existed_still_read(tmp_path):
    log = tmp_path / "old.jsonl"
    log.write_text(json.dumps({
        "schema": "pale.user.run/0.1", "event": "turn", "session": "session-1", "player": "rules",
        "agent": {"kind": "message", "text": "hi"}, "type": "message", "text": "6 of us", "final": False,
        "kinds": ["answer"], "rules": ["party-size"], "faults": [], "notes": [], "source": "rules",
        "reason": "", "roleplay": None,
    }) + "\n")
    report = review_run(load_task(DINNER), read_run(log), None)
    assert report["figures"]["virtual_time_first"] is None and report["figures"]["wall_seconds"] is None
    assert "simulated time: not recorded to not recorded" in render(report)
    assert "real time: not recorded" in render(report)
