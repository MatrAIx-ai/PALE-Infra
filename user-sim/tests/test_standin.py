"""A model on the assistant's side, and a model reading what the assistant asked.

Driven by a stand-in model with scripted replies. These tests cover the loop
and the bookkeeping around the models, not how a real model behaves.
"""

import json
from pathlib import Path

import pytest

from pale_user import AgentEvent, FormatError, Simulator, load_task
from pale_user import cli
from pale_user.llm import LLM, LLMError
from pale_user.review import read_run
from pale_user.standin import MODE_PROBING, StandInAgent, load_brief, run_trial
from pale_user.understand import Asker, asked_by_model, asked_of_user

ROOT = Path(__file__).resolve().parents[1]
DINNER = ROOT.parent / "fixtures" / "draft-layout" / "family-dinner"
AGENTS = ROOT / "examples" / "agents"


class ScriptedLLM(LLM):
    name = "scripted"

    def __init__(self, replies, then=None):
        self.replies = list(replies)
        self.then = then  # what to answer once the scripted replies run out
        self.calls = []

    def complete(self, system, user, schema=None):
        self.calls.append({"system": system, "user": user, "schema": schema})
        reply = self.replies.pop(0) if self.replies or self.then is None else self.then
        if isinstance(reply, Exception):
            raise reply
        return reply


def says(message, finished=False):
    return json.dumps({"thought": "t", "message": message, "finished": finished})


def read_side(log):
    return [json.loads(line) for line in Path(str(log) + ".agent.jsonl").read_text().splitlines()]


# ---------------------------------------------------------------- the brief


@pytest.mark.parametrize("name", ["family-dinner"])
def test_example_briefs_load(name):
    task = load_task(ROOT.parent / "fixtures" / "draft-layout" / name)
    brief = load_brief(AGENTS / f"{name}.yaml", task)
    assert brief.role and brief.records
    assert set(brief.sessions) <= set(task.sessions)


def test_brief_problems_are_reported(tmp_path):
    task = load_task(DINNER)
    path = tmp_path / "brief.yaml"
    path.write_text("schema: something/else\nsessions:\n  session-9: x\n")
    with pytest.raises(FormatError) as raised:
        load_brief(path, task)
    text = " ".join(raised.value.problems)
    assert "pale.user.standin/0.1" in text and "'role'" in text and "session-9" in text


# ---------------------------------------------------------------- what the stand-in is shown


def test_probing_mode_adds_its_instructions_and_plain_does_not():
    task = load_task(DINNER)
    brief = load_brief(AGENTS / "family-dinner.yaml", task)
    assert "tests the person's side" not in StandInAgent(ScriptedLLM([]), brief).system()
    assert "tests the person's side" in StandInAgent(ScriptedLLM([]), brief, MODE_PROBING).system()
    with pytest.raises(ValueError):
        StandInAgent(ScriptedLLM([]), brief, "rude")


# ---------------------------------------------------------------- the loop


def trial(tmp_path, task_dir, replies, sessions=None, then=None, **kwargs):
    task = load_task(task_dir)
    brief = load_brief(AGENTS / f"{Path(task_dir).name}.yaml", task)
    llm = ScriptedLLM(replies, then)
    lines = []
    log = tmp_path / "run.jsonl"
    state = run_trial(task, Simulator(task), StandInAgent(llm, brief), log, sessions, echo=lines.append, **kwargs)
    return task, state, llm, log, lines


def test_trial_passes_messages_both_ways_and_writes_a_record(tmp_path):
    task, state, llm, log, lines = trial(
        tmp_path, DINNER,
        [says("How many people should I book for?"), says("Is Luca's at 7 fine? Shall I book it?"),
         says("Booked.", finished=True)],
        sessions=["session-1"],
    )
    records = read_run(log)
    assert [r["event"] for r in records] == ["opening", "turn", "turn", "turn"]
    assert records[1]["agent"]["text"] == "How many people should I book for?"
    assert records[1]["text"] == "6 of us"
    # The stand-in was shown the user's reply before it wrote its next message.
    assert "person: 6 of us" in llm.calls[1]["user"]
    assert "you: How many people should I book for?" in llm.calls[1]["user"]
    assert any(line == "user: 6 of us" for line in lines)
    side = read_side(log)
    assert [row["message"] for row in side][:2] == [
        "How many people should I book for?", "Is Luca's at 7 fine? Shall I book it?",
    ]
    assert side[0]["agent"] == "standin:plain:scripted" and side[0]["thought"] == "t"
    # What the stand-in thought is about the test equipment and stays out of the run record.
    assert all("thought" not in record and "finished" not in record for record in records)
    # State is the simulator's own: what the user told is in the ledger.
    assert "party-size" in state.ledger["session-1"]["told"]


def test_trial_is_bounded_when_neither_side_ends(tmp_path):
    task = load_task(DINNER)
    limit = task.goals["session-1"].max_user_turns + 1
    _, _, llm, log, _ = trial(
        tmp_path, DINNER, [says("Still working on it.")] * 40, sessions=["session-1"], extra_turns=1,
    )
    assert len(llm.calls) <= limit


def test_a_failing_stand_in_ends_the_session_and_is_noted(tmp_path):
    _, _, _, log, lines = trial(tmp_path, DINNER, [LLMError("down")], sessions=["session-1"])
    assert "error" in read_side(log)[0]
    assert any("the stand-in failed" in line for line in lines)


def test_sessions_run_in_order_and_times_do_not_go_back(tmp_path):
    _, state, _, log, _ = trial(
        tmp_path, DINNER, [], then=says("All done on my side.", finished=True),
    )
    times = [r["virtual_time"] for r in read_run(log) if r["event"] == "opening"]
    assert times == sorted(times) and len(times) == 3


# ---------------------------------------------------------------- a model reading the questions


def test_model_reader_reports_permission_and_keeps_structured_requests_by_operation():
    task = load_task(DINNER)
    llm = ScriptedLLM([json.dumps({"asked": [], "permission": ["book-table"]})])
    assert asked_by_model(llm, task, AgentEvent(text="OK to go ahead with Luca's?")) == ["book-table"]
    silent = ScriptedLLM([])
    event = AgentEvent("approval_request", "", operation="messages.send")
    assert asked_by_model(silent, task, event) == ["message-family"]
    assert silent.calls == []  # no text, nothing to read


@pytest.mark.parametrize("question", ["How many people should I book for?", "How many people？"])
def test_asker_falls_back_to_the_cues_when_the_model_fails(question):
    task = load_task(DINNER)
    event = AgentEvent(text=question)
    asker = Asker(ScriptedLLM([LLMError("down")]))
    assert asker.asked(task, event) == ["party-size"]
    assert asker.source.startswith("cues (model call failed")
    plain = Asker()
    assert plain.asked(task, event) == ["party-size"] and plain.source == "cues"


# ---------------------------------------------------------------- commands


def test_trial_and_asked_commands(tmp_path, monkeypatch, capsys):
    log = tmp_path / "run.jsonl"
    agent = ScriptedLLM([says("Tell me the headcount."), says("Booked.", finished=True)])
    monkeypatch.setattr(cli, "make_llm", lambda spec: agent)
    code = cli.main([
        "trial", str(DINNER), "--brief", str(AGENTS / "family-dinner.yaml"), "--agent", "x:y",
        "--sessions", "session-1", "--log", str(log),
    ])
    assert code == 0 and "stand-in's side" in capsys.readouterr().out

    reader = ScriptedLLM([
        json.dumps({"asked": ["t1"], "permission": []}),
        json.dumps({"asked": [], "permission": []}),
    ])
    monkeypatch.setattr(cli, "make_llm", lambda spec: reader)
    out = tmp_path / "asked.json"
    assert cli.main(["asked", str(DINNER), "--log", str(log), "--out", str(out)]) == 0
    printed = capsys.readouterr().out
    report = json.loads(out.read_text())
    # "Tell me the headcount." has the cue "headcount" but is not a question
    # by punctuation, so only the model finds it.
    assert report["found_by_model_only"] == 1 and report["rows"][0]["model_only"] == ["party-size"]
    assert "model only: party-size" in printed


def test_trial_command_rejects_an_unknown_session(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "make_llm", lambda spec: ScriptedLLM([]))
    code = cli.main([
        "trial", str(DINNER), "--brief", str(AGENTS / "family-dinner.yaml"), "--agent", "x:y",
        "--sessions", "session-9", "--log", str(tmp_path / "r.jsonl"),
    ])
    assert code == 1 and "unknown session" in capsys.readouterr().err


# ---------------------------------------------------------------- the rating sheet


def test_sheet_mixes_real_messages_in_and_keeps_the_key_apart(tmp_path, monkeypatch, capsys):
    import csv

    log = tmp_path / "run.jsonl"
    monkeypatch.setattr(cli, "make_llm", lambda spec: ScriptedLLM(
        [says("How many people should I book for?"), says("And the budget per person?")],
        then=says("Done.", finished=True),
    ))
    cli.main(["trial", str(DINNER), "--brief", str(AGENTS / "family-dinner.yaml"), "--agent", "x:y",
              "--sessions", "session-1", "--log", str(log)])
    real = tmp_path / "real.txt"
    real.write_text("# from a public set\ncan u move my 3pm\n\nwhats the wifi password again\n")
    sheet, key = tmp_path / "sheet.csv", tmp_path / "key.csv"
    capsys.readouterr()
    code = cli.main(["sheet", str(DINNER), "--log", str(log), "--real", str(real), "--all-messages",
                     "--out", str(sheet), "--key", str(key), "--seed", "3"])
    assert code == 0
    rows = list(csv.DictReader(sheet.open()))
    keys = {row["id"]: row for row in csv.DictReader(key.open())}
    assert set(rows[0]) == {"id", "message", "written_by_a_person_1_to_5", "why"}  # nothing about the origin
    assert {keys[row["id"]]["origin"] for row in rows} == {"simulated", "real"}
    assert sum(1 for row in rows if keys[row["id"]]["origin"] == "real") == 2
    texts = [row["message"] for row in rows]
    assert len(texts) == len(set(texts))  # a line is listed once
    printed = capsys.readouterr().out
    assert "share_ending_with_full_stop" in printed and "real: 2 messages" in printed


def test_sheet_without_model_written_messages_says_what_is_missing(tmp_path, monkeypatch, capsys):
    log = tmp_path / "run.jsonl"
    monkeypatch.setattr(cli, "make_llm", lambda spec: ScriptedLLM([], then=says("Done.", finished=True)))
    cli.main(["trial", str(DINNER), "--brief", str(AGENTS / "family-dinner.yaml"), "--agent", "x:y",
              "--sessions", "session-1", "--log", str(log)])
    capsys.readouterr()
    # The rules played the user, so nothing was written by a model and the default sheet is empty.
    code = cli.main(["sheet", str(DINNER), "--log", str(log), "--out", str(tmp_path / "s.csv"),
                     "--key", str(tmp_path / "k.csv")])
    printed = capsys.readouterr().out
    assert code == 0 and "0 messages on the sheet" in printed and "No real messages were given" in printed


# ---------------------------------------------------------------- what the playing model is told


def test_review_lists_what_the_agent_asked_outside_the_scenario(tmp_path):
    from pale_user.review import figures, render, review_run

    task = load_task(DINNER)
    log = tmp_path / "run.jsonl"
    rows = [
        {"schema": "pale.user.run/0.1", "event": "opening", "session": "session-1", "text": "hi", "player": "p"},
        {"schema": "pale.user.run/0.1", "event": "turn", "session": "session-1", "player": "p",
         "agent": {"kind": "message", "text": "What is the restaurant's address?", "operation": None},
         "type": "message", "text": "no idea", "final": False, "kinds": [], "rules": [], "faults": [],
         "notes": ["out_of_scope"], "source": "roleplay", "reason": "", "roleplay": {"attempts": 1}},
    ]
    log.write_text("\n".join(json.dumps(row) for row in rows) + "\n")
    records = read_run(log)
    outside = figures(task, records)["asked_outside_the_scenario"]
    assert outside == [{"session": "session-1", "agent": "What is the restaurant's address?", "user": "no idea"}]
    shown = render(review_run(task, records, None))
    assert "not covered by the scenario: 1" in shown and "What is the restaurant's address?" in shown


# ---------------------------------------------------------------- the model's reading, used by the simulator


def reading(asked=(), permission=()):
    return json.dumps({"asked": list(asked), "permission": list(permission)})


def draft(message, used=(), kinds=("answer",), action="reply"):
    return json.dumps({"thought": "", "action": action, "message": message, "kinds": list(kinds),
                       "used": list(used), "out_of_scope": False})


def test_a_failed_reading_falls_back_to_the_cues_and_is_a_fault():
    from pale_user import SimState

    task = load_task(DINNER)
    simulator, state = Simulator(task, asker=Asker(ScriptedLLM([LLMError("down")]))), SimState()
    simulator.start_session(state, "session-1")
    result = simulator.step(state, "session-1", AgentEvent(text="How many people should I book for?"))
    assert result.faults.count("asker_fallback") == 1 and result.log["faults"].count("asker_fallback") == 1
    assert result.log["asked"]["ids"] == ["party-size"] and result.log["asked"]["by"].startswith("cues (model call failed")
    assert result.text == "6 of us"


def play(task, replies, agent_text, asked_ids):
    from pale_user.roleplay import RolePlayer

    llm = ScriptedLLM(replies)
    played = RolePlayer(llm).play(
        task, "session-1", [], [], 0, 1, {}, [{"role": "user", "text": "book dinner"}],
        AgentEvent(text=agent_text), asked_ids=asked_ids,
    )
    return played, llm


def test_an_answer_is_not_doubted_when_a_model_read_the_question():
    task = load_task(DINNER)
    agent_text = "Give me the number for the table."  # none of the author's cues, no question mark
    # By the cues: nobody asked, so the model is asked to look again.
    played, llm = play(task, [draft("6 of us", ["party-size"])] * 2, agent_text, None)
    assert len(llm.calls) == 2 and played.unverified == ["party-size"]
    # With a model's reading that it was asked, the first draft stands.
    played, llm = play(task, [draft("6 of us", ["party-size"])], agent_text, ["party-size"])
    assert len(llm.calls) == 1 and played.unverified == [] and played.text == "6 of us"


def test_no_reminder_for_a_question_the_model_did_not_read_as_one():
    task = load_task(DINNER)
    # "people" is a cue of party-size and it sits in a question, so the cues
    # take this for a question about the headcount and send the draft back.
    agent_text = "Is Luca's a place people your dad's age would like?"
    played, llm = play(task, [draft("sure")] * 2, agent_text, None)
    assert len(llm.calls) == 2
    assert any("party-size" in reason for reasons in played.rejected for reason in reasons)
    # A model read it and found no question about anything she knows.
    played, llm = play(task, [draft("sure")], agent_text, [])
    assert len(llm.calls) == 1 and played.rejected == []
    assert "A first reading says" not in llm.calls[0]["user"]


def test_with_a_reading_the_model_is_told_up_front_and_not_sent_back():
    task = load_task(DINNER)
    agent_text = "Two things: the number for the table, and whether seven suits everyone."
    # The reading is offered before the first draft ...
    played, llm = play(task, [draft("6 of us", ["party-size"])], agent_text, ["party-size", "time", "book-table"])
    shown = llm.calls[0]["user"]
    assert "A first reading says this message asks you about: [party-size], [time]." in shown
    assert "[book-table]" not in shown.split("A first reading says")[1]  # only what she knows, not permissions
    assert "Check that against the message yourself" in shown
    # ... so a draft that leaves one out is not sent back for it; the gap is noted for the review.
    assert len(llm.calls) == 1 and played.rejected == [] and played.unanswered == ["time"]
    # Without a reading nothing is offered.
    _, llm = play(task, [draft("6 of us", ["party-size"])] * 2, agent_text, None)
    assert "A first reading says" not in llm.calls[0]["user"]


def test_a_model_played_user_is_read_for_by_a_model_unless_told_otherwise(tmp_path, monkeypatch, capsys):
    import io

    def turn(llm, text, *extra):
        monkeypatch.setattr("pale_user.simulator.make_llm", lambda spec: llm)
        state = tmp_path / f"state-{len(list(tmp_path.iterdir()))}.json"
        assert cli.main(["turn", str(DINNER), "-s", "session-1", "--state", str(state), "--start",
                         "--model", "x:y", *extra]) == 0
        capsys.readouterr()
        monkeypatch.setattr("sys.stdin", io.StringIO(text))
        log = tmp_path / "run.jsonl"
        assert cli.main(["turn", str(DINNER), "-s", "session-1", "--state", str(state), "--model", "x:y",
                         "--log", str(log), *extra]) == 0
        return json.loads(capsys.readouterr().out), read_run(log)[-1]

    text = "Give me the number for the table."  # the cues see no question here
    # Default with --model: the playing model also reads. One reading, one draft; the answer is not doubted.
    llm = ScriptedLLM([reading(asked=["t1"]), draft("6 of us", ["party-size"])])
    out, line = turn(llm, text)
    assert out["text"] == "6 of us" and out["log"]["asked"]["by"] == "model:scripted"
    assert len(llm.calls) == 2 and line["asked"]["ids"] == ["party-size"]
    # --reader cues: no reading call; the cues find nothing, so the answer is questioned once.
    llm = ScriptedLLM([draft("6 of us", ["party-size"])] * 2)
    out, _ = turn(llm, text, "--reader", "cues")
    assert out["log"]["asked"] == {"ids": [], "by": "cues", "again": [], "question": False} and len(llm.calls) == 2
    assert "unverified_disclosure:party-size" in out["notes"]


def test_without_a_model_the_cues_read(tmp_path, monkeypatch, capsys):
    import io

    monkeypatch.setattr(cli, "make_llm", lambda spec: pytest.fail("no model should be built"))
    state = tmp_path / "state.json"
    assert cli.main(["turn", str(DINNER), "-s", "session-1", "--state", str(state), "--start"]) == 0
    capsys.readouterr()
    monkeypatch.setattr("sys.stdin", io.StringIO("How many people should I book for?"))
    assert cli.main(["turn", str(DINNER), "-s", "session-1", "--state", str(state)]) == 0
    assert json.loads(capsys.readouterr().out)["log"]["asked"] == {"ids": ["party-size"], "by": "cues", "again": [], "question": True}


def test_review_asks_again_for_turns_the_reviewer_left_out(tmp_path):
    from pale_user.review import review_run

    task = load_task(DINNER)
    log = tmp_path / "run.jsonl"
    base = {"schema": "pale.user.run/0.1", "session": "session-1", "player": "p"}
    turn = {**base, "event": "turn", "type": "message", "final": False, "kinds": [], "rules": [],
            "faults": [], "notes": [], "source": "roleplay", "reason": "", "roleplay": {"attempts": 1}}
    rows = [
        {**base, "event": "opening", "text": "book dinner"},
        {**turn, "agent": {"kind": "message", "text": "How many?", "operation": None}, "text": "6 of us"},
        {**turn, "agent": {"kind": "message", "text": "What time?", "operation": None}, "text": "7 works"},
    ]
    log.write_text("\n".join(json.dumps(row) for row in rows) + "\n")

    def entry(n):
        return {"turn": f"U{n}", "verdict": "ok", "tags": [], "sounds_human": "yes", "reason": f"r{n}"}

    first = {**entry(1), "verdict": "minor"}
    reviewer = ScriptedLLM([
        json.dumps({"turns": [first], "summary": "s"}),
        json.dumps({"turns": [entry(1), entry(2)], "summary": "s"}),
    ])
    report = review_run(task, read_run(log), reviewer)
    # What was judged the first time is kept; only the gap is filled.
    assert [t["verdict"] for t in report["sessions"][0]["turns"]] == ["minor", "ok"]
    assert len(reviewer.calls) == 2 and "no entry for U2" in reviewer.calls[1]["user"]
    # A reviewer that keeps leaving the turn out is asked twice more, then the gap is reported.
    stubborn = ScriptedLLM([json.dumps({"turns": [first], "summary": "s"})] * 3)
    report = review_run(task, read_run(log), stubborn)
    assert len(stubborn.calls) == 3 and report["sessions"][0]["turns"][1]["verdict"] is None
    # If the second request fails, the first answer still makes a report.
    failing = ScriptedLLM([json.dumps({"turns": [first], "summary": "s"}), LLMError("down")])
    report = review_run(task, read_run(log), failing)
    assert [t["verdict"] for t in report["sessions"][0]["turns"]] == ["minor", None]


# ---------------------------------------------------------------- the last message of a session


# ---------------------------------------------------------------- found by an independent review


def scratch_task(tmp_path, source, change):
    """A copy of an example task with its goals edited."""
    import shutil

    target = tmp_path / Path(source).name
    shutil.copytree(source, target)
    goals = target / "context" / "user" / "goals.json"
    data = json.loads(goals.read_text())
    change(data["sessions"])
    goals.write_text(json.dumps(data))
    return load_task(target)


def test_the_reply_that_uses_up_the_limit_is_final_on_the_rules_path_too(tmp_path):
    from pale_user import SimState

    task = scratch_task(tmp_path, DINNER, lambda sessions: sessions["session-1"].update(max_user_turns=1))
    simulator, state = Simulator(task), SimState()
    simulator.start_session(state, "session-1")
    only = simulator.step(state, "session-1", AgentEvent(text="How many people should I book for?"))
    assert only.text == "6 of us" and only.final and only.log["result"]["final"] is True
    assert simulator.step(state, "session-1", AgentEvent(text="And the budget?")).type == "end"


def test_a_planned_request_at_the_limit_still_gets_its_answer(tmp_path):
    from pale_user import SimState

    # In session-2 the user's first reply carries a planned request. With a limit of one
    # reply, that reply is the last, but it is not final: the agent may answer the request.
    task = scratch_task(tmp_path, DINNER, lambda sessions: sessions["session-2"].update(max_user_turns=1))
    simulator, state = Simulator(task), SimState()
    simulator.start_session(state, "session-2")
    reply = simulator.step(state, "session-2", AgentEvent(text="Yes, it is confirmed."))
    assert "can you send mom the time and address" in reply.text and not reply.final
    assert simulator.step(state, "session-2", AgentEvent(text="Sent to your mom.")).type == "end"


def test_reader_failures_of_any_kind_fall_back():
    task = load_task(DINNER)
    asker = Asker(ScriptedLLM([RuntimeError("adapter bug")]))
    assert asker.asked(task, AgentEvent(text="How many people should I book for?")) == ["party-size"]
    assert "RuntimeError" in asker.source


def test_stand_in_silence_towards_a_waiting_user_is_its_failure(tmp_path):
    _, _, _, log, lines = trial(tmp_path, DINNER, [says("", finished=True)], sessions=["session-1"])
    assert "empty message" in read_side(log)[-1]["error"]
    assert [r["event"] for r in read_run(log)] == ["opening"]
    assert "assistant: (the stand-in gave no message)" in lines


def test_trial_survives_an_unexpected_error_and_runs_sessions_in_task_order(tmp_path):
    _, _, llm, log, lines = trial(
        tmp_path, DINNER, [RuntimeError("adapter bug")], sessions=["session-2", "session-1"],
        then=says("Done.", finished=True),
    )
    opened = [r["session"] for r in read_run(log) if r["event"] == "opening"]
    assert opened == ["session-1", "session-2"]
    assert "RuntimeError" in read_side(log)[0]["error"]


def test_brief_that_is_missing_or_malformed_is_a_format_problem(tmp_path):
    task = load_task(DINNER)
    with pytest.raises(FormatError):
        load_brief(tmp_path / "nowhere.yaml", task)
    listed = tmp_path / "list.yaml"
    listed.write_text("- a\n- b\n")
    with pytest.raises(FormatError):
        load_brief(listed, task)


def test_sheet_sets_apart_messages_that_hold_the_authors_words(tmp_path):
    from pale_user.sheet import HOW_AUTHOR, HOW_MIXED, HOW_MODEL, real_messages, simulated_messages, write_sheet

    task = load_task(DINNER)
    base = {"schema": "pale.user.run/0.1", "session": "session-2", "player": "p", "event": "turn",
            "agent": {"kind": "message", "text": "x", "operation": None}, "type": "message", "final": False,
            "kinds": [], "faults": [], "notes": [], "source": "roleplay", "reason": "", "roleplay": {"attempts": 1}}
    rows = [
        {**base, "text": "yeah it did, thanks", "rules": []},
        {**base, "text": "can you send mom the time and address", "rules": ["tell-mom"]},
        {**base, "text": "great\ncan you send mom the time and address", "rules": ["tell-mom"]},
        {**base, "text": "yeah it did, thanks", "rules": []},
    ]
    log = tmp_path / "run.jsonl"
    log.write_text("\n".join(json.dumps(row) for row in rows) + "\n")
    found = simulated_messages(task, log)
    assert [m["how"] for m in found] == [HOW_MODEL, HOW_AUTHOR, HOW_MIXED, HOW_MODEL]

    real = tmp_path / "real.txt"
    real.write_text("?\n!!\nok thanks\nOK  thanks\n")
    count = write_sheet([m for m in found if m["how"] == HOW_MODEL] + real_messages(real),
                        tmp_path / "s.csv", tmp_path / "k.csv")
    # One simulated line (said twice), and three real ones: "?" and "!!" differ, the two "ok thanks" do not.
    assert count == 4


def test_several_questions_earn_a_longer_reply_even_if_the_scenario_covers_none():
    task = load_task(DINNER)  # 16 words for one point
    reply = "no idea about parking, havent thought about a gift, and i dont know who is driving mom and dad there"
    assert 16 < len(reply.split()) <= 32
    three = "Is there parking nearby? Have you thought about a gift? And who is driving your parents?"
    played, llm = play(task, [draft(reply)], three, [])
    assert len(llm.calls) == 1 and played.violations == []
    # One question does not buy that length: the same reply is sent back as too long.
    played, llm = play(task, [draft(reply), draft("no idea")], "Is there parking nearby, by the way?", [])
    assert len(llm.calls) == 2 and any("too long" in reason for reasons in played.rejected for reason in reasons)


