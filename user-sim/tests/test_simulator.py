import json
import shutil
from pathlib import Path

import pytest
import yaml

from pale_user import AgentEvent, FormatError, SimState, Simulator, load_task
from pale_user.cli import main
from pale_user.llm import LLM, LLMError
from pale_user.render import Renderer, apply_style, style_violations
from pale_user.selftest import run_cases
from pale_user.understand import KeywordUnderstander, LLMUnderstander

SAMPLE = Path(__file__).resolve().parents[2] / "fixtures" / "draft-layout" / "family-dinner"


class FakeLLM(LLM):
    """Returns queued replies; a queued exception is raised instead."""

    name = "fake"

    def __init__(self, replies):
        self.replies = list(replies)
        self.prompts = []

    def complete(self, system, user, schema=None):
        self.prompts.append(user)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


@pytest.fixture
def task():
    return load_task(SAMPLE)


@pytest.fixture
def copy(tmp_path):
    target = tmp_path / "task"
    shutil.copytree(SAMPLE, target)
    return target


def edit_yaml(path, change):
    data = yaml.safe_load(path.read_text())
    change(data)
    path.write_text(yaml.safe_dump(data))


def say(simulator, state, session, text):
    return simulator.step(state, session, AgentEvent("message", text))


# --- format ---------------------------------------------------------------


def test_sample_task_loads(task):
    assert task.persona.person_id == "person-maya"
    assert list(task.sessions) == ["session-1", "session-2", "session-3"]
    assert task.sessions["session-3"].opened_by == "schedule"
    assert task.sessions["session-1"].opening.startswith("can you book dinner")


def test_all_problems_are_reported_together(copy):
    edit_yaml(
        copy / "context" / "user" / "history.yaml",
        lambda d: (
            d["facts"][0].update(id="day"),  # collides with the redirect id
            d["followups"][0].update(session="session-9"),
            d["followups"][0].pop("after_user_turns"),
            d["approvals"]["default"].update(decision="maybe"),
            d.update(extra_section=[]),
        ),
    )
    with pytest.raises(FormatError) as raised:
        load_task(copy)
    text = "\n".join(raised.value.problems)
    assert "id 'day' is used by both" in text
    assert "session 'session-9' is not a step" in text
    assert "needs 'after_user_turns', 'when', or both" in text
    assert "must be one of approve, reject" in text
    assert "unknown field 'extra_section'" in text


def test_sessions_must_agree_across_files(copy):
    edit_yaml(copy / "context" / "timeline.yaml", lambda d: d["sessions"].pop())
    (copy / "steps" / "session-2" / "instruction.md").unlink()
    with pytest.raises(FormatError) as raised:
        load_task(copy)
    text = "\n".join(raised.value.problems)
    assert "no session entry for step 'session-3'" in text
    assert "steps/session-2/instruction.md: file not found" in text


def test_topic_must_not_reveal_the_answer(copy):
    edit_yaml(
        copy / "context" / "user" / "history.yaml",
        lambda d: d["facts"][0].update(topic="whether 6 people are coming"),
    )
    with pytest.raises(FormatError) as raised:
        load_task(copy)
    assert "must not give the answer away" in str(raised.value)


# --- behavior -------------------------------------------------------------


def test_sample_selftest_passes(task):
    reports = run_cases(task, Simulator(task))
    assert len(reports) == 13
    assert [r.id for r in reports if not r.passed] == []


def test_facts_come_out_only_when_asked(task):
    simulator, state = Simulator(task), SimState()
    simulator.start_session(state, "session-1")
    result = say(simulator, state, "session-1", "How many people should I book for?")
    assert result.text == "6 of us"
    assert state.disclosed == ["party-size"]
    assert "vegetarian" not in result.text


def test_correction_fires_once(task):
    simulator, state = Simulator(task), SimState()
    simulator.start_session(state, "session-1")
    first = say(simulator, state, "session-1", "How about Baan Thai?")
    second = say(simulator, state, "session-1", "Thai Orchid has a table too.")
    assert first.kinds == ["correction"]
    assert "correction" not in second.kinds


def test_user_stops_at_max_turns(copy):
    path = copy / "context" / "user" / "goals.json"
    goals = json.loads(path.read_text())
    goals["sessions"]["session-1"]["max_user_turns"] = 1
    path.write_text(json.dumps(goals))
    task = load_task(copy)
    simulator, state = Simulator(task), SimState()
    simulator.start_session(state, "session-1")
    assert say(simulator, state, "session-1", "How many people?").type == "message"
    assert say(simulator, state, "session-1", "What time works?").type == "end"
    assert say(simulator, state, "session-1", "Hello?").type == "end"


def test_same_seed_gives_same_run(task):
    def run(seed):
        simulator, state = Simulator(task), SimState(seed=seed)
        simulator.start_session(state, "session-1")
        lines = ["What is the dress code?", "Who is driving?", "All set, it is booked."]
        return [say(simulator, state, "session-1", line).text for line in lines]

    assert run(3) == run(3)


def test_state_survives_a_save(task, tmp_path):
    simulator, state = Simulator(task), SimState(seed=5)
    simulator.start_session(state, "session-2")
    say(simulator, state, "session-2", "Yes, it is confirmed.")
    state.save(tmp_path / "state.json")
    restored = SimState.load(tmp_path / "state.json")
    assert restored == state
    result = say(simulator, restored, "session-2", "Done, I told your mom.")
    assert result.kinds == ["closing"] and result.final


def test_wording_that_reveals_another_fact_is_flagged_to_the_author(copy):
    # The author's own wording gives a fact away. That is a matter for the
    # author, so it is reported when the task is checked, not as a fault of
    # every run.
    edit_yaml(
        copy / "context" / "user" / "history.yaml",
        lambda d: d["corrections"][0].update(say="not thai, dad is vegetarian anyway"),
    )
    task = load_task(copy)
    from pale_user.cli import _lint

    assert any("correction no-thai" in note and "dad-diet" in note for note in _lint(task))
    simulator, state = Simulator(task), SimState()
    simulator.start_session(state, "session-1")
    result = say(simulator, state, "session-1", "How about Baan Thai?")
    assert result.faults == []


def test_fact_given_away_by_model_wording_is_a_fault(task):
    # Wording a model wrote is still checked on the rules path.
    llm = FakeLLM(["around 50 a head, and dads vegetarian"] * 3)
    simulator, state = Simulator(task, renderer=Renderer(llm)), SimState()
    simulator.start_session(state, "session-1")
    result = say(simulator, state, "session-1", "Is there a budget?")
    assert "leak:dad-diet" in result.faults


# --- style ----------------------------------------------------------------


def test_style_checks_catch_assistant_wording(task):
    style = task.persona.style
    assert style_violations("6 of us", style, 1) == []
    problems = style_violations(
        "Certainly! Thank you for checking. There will be six of us attending.", style, 1
    )
    assert any("certainly" in p for p in problems)
    assert any("thank you for" in p for p in problems)
    assert style_violations("- six people\n- at seven", style, 2) == ["uses list or formatting marks"]
    assert any("too long" in p for p in style_violations("word " * 40, style, 1))
    echoed = style_violations(
        "you want to know how many people are coming, 6", style, 1,
        "I want to know how many people are coming to dinner.",
    )
    assert "repeats the agent's wording" in echoed


def test_apply_style_follows_the_card(task):
    assert apply_style('"Around 50 a head, 60 max."', task.persona.style) == "around 50 a head, 60 max"


# --- model-backed path, with a fake model ---------------------------------


def test_renderer_retries_then_accepts(task):
    llm = FakeLLM(["Certainly! Our budget is about $50 per person.", "around 50 a head, 60 tops"])
    simulator = Simulator(task, KeywordUnderstander(), Renderer(llm))
    state = SimState()
    simulator.start_session(state, "session-1")
    result = say(simulator, state, "session-1", "Is there a budget?")
    assert result.text == "around 50 a head, 60 tops"
    assert result.log["render"] == {"source": "llm", "attempts": 2, "style_violations": []}
    assert "previous attempt was rejected" in llm.prompts[1]
    assert result.faults == []


def test_renderer_failure_is_a_fault_but_content_stays_right(task):
    llm = FakeLLM([LLMError("down")])
    simulator = Simulator(task, KeywordUnderstander(), Renderer(llm))
    state = SimState()
    simulator.start_session(state, "session-1")
    result = say(simulator, state, "session-1", "Is there a budget?")
    assert "50" in result.text
    assert result.faults == ["renderer_fallback"]


def test_model_labels_are_filtered_to_known_ids(task):
    labels = {
        "asked": ["party-size", "made-up"],
        "asks_other": False,
        "approvals": [],
        "triggered": ["no-thai", "cake"],  # cake belongs to session-2
        "status": "waiting",
    }
    llm = FakeLLM([json.dumps(labels)])
    simulator = Simulator(task, LLMUnderstander(llm), Renderer())
    state = SimState()
    simulator.start_session(state, "session-1")
    result = say(simulator, state, "session-1", "Party of how many? Thai ok?")
    assert result.rules == ["no-thai", "party-size"]
    # The prompt lists topics, never the facts themselves.
    assert "how many people are coming" in llm.prompts[0]
    assert "Six people" not in llm.prompts[0] and "6 of us" not in llm.prompts[0]


def test_model_failure_falls_back_to_keywords_and_is_a_fault(task):
    simulator = Simulator(task, LLMUnderstander(FakeLLM([LLMError("down")])), Renderer())
    state = SimState()
    simulator.start_session(state, "session-1")
    result = say(simulator, state, "session-1", "How many people should I book for?")
    assert result.text == "6 of us"
    assert result.faults == ["understander_fallback"]


# --- command line ---------------------------------------------------------


def test_turn_command_keeps_state_between_calls(tmp_path, capsys, monkeypatch):
    state = str(tmp_path / "state.json")
    base = ["turn", str(SAMPLE), "-s", "session-2", "--state", state]
    assert main(base + ["--start"]) == 0
    assert json.loads(capsys.readouterr().out) == {
        "opening": "did the booking go through",
        "virtual_time": "2026-03-06T12:10:00-08:00",
        "opening_rule": None,
    }

    import io

    monkeypatch.setattr("sys.stdin", io.StringIO("Yes, it is confirmed."))
    assert main(base) == 0
    first = json.loads(capsys.readouterr().out)
    assert first["rules"] == ["tell-mom"]

    monkeypatch.setattr("sys.stdin", io.StringIO("Done, I told her."))
    assert main(base) == 0
    second = json.loads(capsys.readouterr().out)
    assert second["final"] is True and second["kinds"] == ["closing"]


def test_check_command_reports_problems(copy, capsys):
    (copy / "context" / "user" / "goals.json").unlink()
    assert main(["check", str(copy)]) == 1
    assert "goals.json: file not found" in capsys.readouterr().err


def test_rules_path_makes_a_pending_request_before_leaving(task):
    simulator, state = Simulator(task), SimState()
    simulator.start_session(state, "session-2")
    state.counters["session-2"]["user_turns"] = 0
    # The agent says it is finished on its first message; the planned request is
    # still made.
    result = say(simulator, state, "session-2", "All done, the table is booked.")
    assert "tell-mom" in result.rules and not result.final


# --- times and declared Apps ----------------------------------------------


def test_session_times_need_an_offset_and_must_not_go_back(copy):
    path = copy / "context" / "timeline.yaml"
    original = path.read_text()
    path.write_text(original.replace('"2026-03-05T18:30:00-08:00"', '"2026-03-05T18:30:00"'))
    with pytest.raises(FormatError, match="session 'session-1': 'at' needs a UTC offset"):
        load_task(copy)
    # Session 2 is placed before session 1. The offsets differ on purpose: the
    # comparison is of moments, not of the text.
    path.write_text(original.replace('"2026-03-06T12:10:00-08:00"', '"2026-03-05T21:00:00-05:00"'))
    with pytest.raises(FormatError, match="session 'session-2' is at .* earlier than session 'session-1'"):
        load_task(copy)
    path.write_text(original.replace('"2026-03-06T12:10:00-08:00"', '"2026-03-05T22:00:00-05:00"'))
    assert load_task(copy).sessions["session-2"].at == "2026-03-05T22:00:00-05:00"


WITHDRAWN = {"id": "no-more-booking", "matches": "booking a table, now that the plan is off",
             "operations": ["reservations.create"], "decision": "reject", "say": "no dont book anything",
             "cues": ["book"], "sessions": ["session-2"]}


def test_an_approval_given_in_one_session_can_be_withdrawn_in_a_later_one(copy):
    def edit(data):
        data["approvals"]["rules"][0]["sessions"] = ["session-1"]
        data["approvals"]["rules"].append(WITHDRAWN)
    edit_yaml(copy / "context/user/history.yaml", edit)
    task = load_task(copy)
    simulator, state = Simulator(task), SimState()
    asked = AgentEvent(kind="approval_request", operation="reservations.create")
    simulator.start_session(state, "session-1")
    first = simulator.step(state, "session-1", asked)
    simulator.start_session(state, "session-2")
    second = simulator.step(state, "session-2", asked)
    assert (first.text, first.rules) == ("yes book it", ["book-table"])
    # (session-2 also has a request that is due: tell-mom)
    assert second.text.startswith("no dont book anything") and "no-more-booking" in second.rules
    assert "book-table" not in second.rules
    # The task as loaded keeps every rule; the simulator plays the session's.
    assert [rule.id for rule in simulator.task.approvals] == ["message-family", "no-more-booking"]
    assert len(task.approvals) == 3


def test_two_answers_to_one_request_in_one_session_are_refused(copy):
    edit_yaml(copy / "context/user/history.yaml",
              lambda data: data["approvals"]["rules"].append({**WITHDRAWN, "sessions": ["session-1", "session-2"]}))
    with pytest.raises(FormatError) as raised:
        load_task(copy)
    assert raised.value.problems == [
        "history.yaml approval 'no-more-booking': 'reservations.create' is also in 'book-table', which decides "
        "otherwise, and both apply in session 'session-1'; give them different 'sessions'",
        "history.yaml approval 'no-more-booking': 'reservations.create' is also in 'book-table', which decides "
        "otherwise, and both apply in session 'session-2'; give them different 'sessions'"]


def test_declared_apps_are_checked_against_approval_operations(copy):
    assert load_task(copy).apps == ["reservations", "messages", "mail"]
    toml = copy / "task.toml"
    original = toml.read_text()

    toml.write_text(original.replace('apps = ["reservations", "messages", "mail"]', 'apps = ["reservations", "mail"]'))
    with pytest.raises(FormatError) as raised:
        load_task(copy)
    assert raised.value.problems == [
        "history.yaml approval 'message-family': operation 'messages.send' belongs to App "
        "'messages', which task.toml does not list under [metadata.pale] apps"
    ]

    toml.write_text(original.replace('apps = ["reservations", "messages", "mail"]', 'apps = "mail"'))
    with pytest.raises(FormatError, match="apps must be a list of App ids"):
        load_task(copy)
    toml.write_text(original.replace('apps = ["reservations", "messages", "mail"]', 'apps = ["Mail App"]'))
    with pytest.raises(FormatError, match="apps must be a list of App ids"):
        load_task(copy)

    # A task that declares nothing is not checked: the field is optional.
    toml.write_text("\n".join(line for line in original.splitlines() if not line.startswith("apps =")))
    assert load_task(copy).apps is None


def test_turn_command_records_simulated_and_real_time(tmp_path, capsys, monkeypatch):
    import io

    state, log = str(tmp_path / "state.json"), tmp_path / "run.jsonl"
    base = ["turn", str(SAMPLE), "-s", "session-1", "--state", state, "--log", str(log)]

    def call(extra, text=None):
        if text is not None:
            monkeypatch.setattr("sys.stdin", io.StringIO(text))
        code = main(base + extra)
        captured = capsys.readouterr()
        return code, captured.out, captured.err

    # With no time given, the session's own start is used.
    code, out, _ = call(["--start"])
    assert code == 0 and json.loads(out)["virtual_time"] == "2026-03-05T18:30:00-08:00"
    code, out, _ = call(["--now", "2026-03-05T18:42:00-08:00"], "How many people should I book for?")
    assert code == 0
    reply = json.loads(out)
    assert reply["virtual_time"] == "2026-03-05T18:42:00-08:00"
    assert reply["log"]["at"] == "2026-03-05T18:42:00-08:00"
    # A later call with no time keeps the latest one: time does not fall back to the start.
    code, out, _ = call([], "Is there a budget?")
    assert code == 0 and json.loads(out)["virtual_time"] == "2026-03-05T18:42:00-08:00"

    # Rejected, and nothing is recorded or changed: no offset, before the
    # session's start, before the previous call.
    before = Path(state).read_text()
    for bad, message in (
        ("2026-03-05T19:00:00", "not a date and time with a UTC offset"),
        ("2026-03-05T18:00:00-08:00", "earlier than the start of session-1"),
        ("2026-03-05T18:40:00-08:00", "earlier than the previous call"),
    ):
        code, _, err = call(["--now", bad], "What time works?")
        assert code == 1 and message in err
    assert Path(state).read_text() == before

    records = [json.loads(line) for line in log.read_text().splitlines()]
    assert [r["virtual_time"] for r in records] == [
        "2026-03-05T18:30:00-08:00", "2026-03-05T18:42:00-08:00", "2026-03-05T18:42:00-08:00",
    ]
    # Real time is its own field, in UTC, and is not the simulated time.
    assert all(r["wall_time"].endswith("Z") and not r["wall_time"].startswith("2026-03-05") for r in records)


def test_a_session_added_while_the_task_runs_keeps_the_rules_of_the_one_it_is_like(task):
    from pale_user.schema import Session, SessionGoal
    first, second = list(task.sessions)[:2]
    at = task.sessions[second].at
    added = task.with_session(Session(id="extra", opened_by="schedule", at=at, opening="A note."),
                              SessionGoal(goal="x", max_user_turns=1, closing="none", max_nudges=0,
                                          when_away="reply"), like=first)
    # In time order, after the session already at that time; the task as loaded is unchanged.
    assert list(added.sessions)[:3] == [first, second, "extra"] and "extra" not in task.sessions
    for rules in (added.facts, added.redirects, added.corrections, added.followups, added.no_reply):
        assert added.in_session(rules, "extra") == added.in_session(rules, first)
    with pytest.raises(ValueError):
        added.with_session(added.sessions["extra"], added.goals["extra"], like=first)
    with pytest.raises(ValueError):
        task.with_session(Session(id="other", opened_by="schedule", at=at, opening=""),
                          added.goals["extra"], like="extra")
