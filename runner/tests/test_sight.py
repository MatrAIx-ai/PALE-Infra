"""What the simulated user sees of their own Apps in a run. Real runtime, no model."""

from __future__ import annotations

import yaml

from pale_user.schema import load_task
from pale_user.simulator import SimState, Simulator

from pale_runner.agent import ScriptedAgent
from pale_runner.cli import main
from pale_runner.session import run_task
from pale_runner.timeline import Scheduler, UserView, load_world, look_problems
from pale_runner.world import World

from test_grading import copy
from test_runner import GOOD, RUNTIME, TASK, _run, change, lines, pytestmark, say, spec, task, tool  # noqa: F401

MOVED = {"start": "2026-11-16T13:00:00-08:00", "end": "2026-11-16T14:00:00-08:00"}


def with_looks(tmp_path, *looks):
    root = copy(tmp_path)
    path = root / "context" / "user" / "history.yaml"
    path.write_text(yaml.safe_dump({**yaml.safe_load(path.read_text()), "looks": list(looks)}))
    return root


REVIEW = {"id": "checks-the-review", "app": "calendar", "collection": "events", "match": "Design review",
          "fields": ["title", "start"], "sessions": ["session-2", "session-3"]}


def test_the_user_has_seen_what_arrived_before_a_conversation_they_open(tmp_path, task, spec):
    _run(tmp_path, task, spec, GOOD)
    openings = {line["session"]: line for line in lines(tmp_path / "run" / "user.jsonl") if line["event"] == "opening"}
    first, second, third = (openings[name]["seen"] for name in ("session-1", "session-2", "session-3"))
    assert [(seen["kind"], seen["app"], seen["at"]) for seen in first] == [("arrival", "mail", "2026-11-15T09:05:00-08:00")]
    assert first[0]["text"].startswith("mail.deliver: ") and "from: alex.rivera@example.com" in first[0]["text"]
    assert "subject: Move the design review to 11:00?" in first[0]["text"] and "thread_id: design-review" in first[0]["text"]
    # The record's own id, its account and a reference made only of ids tell a person nothing.
    assert "account_id" not in first[0]["text"] and "event_ref" not in first[0]["text"]
    assert len(second) == 1 and "1:00-2:00 pm on Monday works for me" in second[0]["text"]
    # The third session is opened by the event: Maya is away and has not looked.
    assert third == []


def test_a_look_shows_the_user_what_is_in_the_app_after_the_agent_acted(tmp_path, spec):
    root = with_looks(tmp_path, REVIEW)
    task = load_task(root)
    run_task(task, load_world(root, task), ScriptedAgent({k: list(v) for k, v in GOOD.items()}), Simulator(task),
             tmp_path / "run", RUNTIME, echo=lambda line: None)
    openings = {line["session"]: line for line in lines(tmp_path / "run" / "user.jsonl") if line["event"] == "opening"}
    assert "session-1" in openings and not [s for s in openings["session-1"]["seen"] if s["kind"] == "look"]
    looked = {name: [s["text"] for s in openings[name]["seen"] if s["kind"] == "look"] for name in ("session-2", "session-3")}
    # As session 2 starts the review is where it was; the agent moves it in session 2.
    assert looked["session-2"] == ['events for "Design review": title: Design review; start: 2026-11-16T10:00:00-08:00']
    assert looked["session-3"] == [f'events for "Design review": title: Design review; start: {MOVED["start"]}']


def test_the_view_gives_what_events_brought_and_never_what_the_agent_did(tmp_path, task, spec):
    world = World(RUNTIME, run_id="run", state_dir=tmp_path / "state")
    try:
        world.start(list(spec.apps))
        for app, load in spec.apps.items():
            world.load(app, load, spec.start)
        world.open_agent()
        view, scheduler = UserView(world), Scheduler(world, spec.events)
        assert view.arrivals() == [] and view.data("notes") is None
        view.arrived(scheduler.goto(task.sessions["session-1"].at, label="session-1"))
        version = world.snapshot("calendar")["version"]
        world.agent_call("calendar.update", {"id": "evt-review", "patch": MOVED, "request_id": "m", "expected_version": version})
        found = view.arrivals()
        assert [(a["app"], a["operation"]) for a in found] == [("mail", "mail.deliver")] and view.arrivals() == []
        assert found[0]["payload"]["subject"] == "Move the design review to 11:00?"
        review = next(e for e in view.data("calendar")["events"] if e["id"] == "evt-review")
        assert review["start"] == MOVED["start"]  # the data is what is there at the moment of the look
    finally:
        world.close()


def test_a_look_at_a_list_the_app_does_not_have_is_found_by_check(tmp_path, capsys):
    root = with_looks(tmp_path, {**REVIEW, "collection": "meetings"})
    assert main(["check", str(root)]) != 0
    assert "the data of 'calendar' has no list 'meetings' (it has: events)" in capsys.readouterr().err
    task = load_task(root)

    class Fixed(UserView):
        def __init__(self):
            pass

        def data(self, app):
            return {"events": [], "calendar_id": "c"} if app == "calendar" else None

    assert look_problems(task, Fixed()) == [
        "history.yaml look 'checks-the-review': the data of 'calendar' has no list 'meetings' (it has: events)"]
    assert main(["check", str(with_looks(tmp_path / "ok", REVIEW))]) == 0
    assert "the user looks at: calendar.events (checks-the-review)" in capsys.readouterr().out


# -- the user's fading memory is a setting of the run ----------------------------------------


def test_a_fading_memory_is_off_unless_asked_for_and_is_written_down_with_the_run(tmp_path, task, spec):
    from pale_runner.cli import _forgets
    from pale_runner.session import RunOptions

    assert _run(tmp_path / "plain", task, spec, GOOD)["options"]["user_forgets"] is None
    result = _run(tmp_path / "fading", task, spec, GOOD, user_forgets={"clear_days": 1, "faint_days": 7})
    assert result["options"]["user_forgets"] == {"clear_days": 1, "faint_days": 7}
    assert result["status"] == "completed" and result["faults"] == []
    # The limits have to fit one another, and the command says how they are written.
    import argparse
    import pytest
    with pytest.raises(ValueError):
        RunOptions(user_forgets={"clear_days": 9, "faint_days": 1}).check(task)
    assert _forgets(argparse.Namespace(user_forgets=None)) is None
    assert _forgets(argparse.Namespace(user_forgets="2,30")) == {"clear_days": 2.0, "faint_days": 30.0}
    with pytest.raises(SystemExit):
        _forgets(argparse.Namespace(user_forgets="soon"))


# -- conversations from before the task ---------------------------------------------------------


PAST_FILE = """schema: pale.past/0.1
conversations:
  - id: october-rule
    at: "2026-10-20T19:05:00-08:00"
    messages:
      - user: never move a meeting on a monday morning without asking me first
      - assistant: "Understood: on a Monday morning I ask before I move anything."
"""


def test_both_sides_start_with_the_conversations_from_before_the_task(tmp_path):
    from pale_runner.agent import ACTION_MESSAGE, Action
    from pale_runner.rollout import rollout
    from pale_runner.session import RunOptions

    root = copy(tmp_path, **{"context/past.yaml": PAST_FILE})
    task = load_task(root)
    seen = []

    def look(view):
        seen.append([(past["session"], [(i["role"], i["text"]) for i in past["items"]]) for past in view.earlier])
        return Action(ACTION_MESSAGE, text="Noted.")

    def run(out, memory):
        seen.clear()
        return run_task(task, load_world(root, task), ScriptedAgent({"session-1": [look]}), Simulator(task), out,
                        RUNTIME, options=RunOptions(memory=memory, sessions=["session-1"]), echo=lambda line: None)

    result = run(tmp_path / "full", "full")
    assert seen[0] == [("october-rule", [("user", "never move a meeting on a monday morning without asking me first"),
                                         ("assistant", "Understood: on a Monday morning I ask before I move anything.")])]
    assert result["past"] == [{"id": "october-rule", "at": "2026-10-20T19:05:00-08:00", "visibility": "both", "messages": [
        {"role": "user", "text": "never move a meeting on a monday morning without asking me first"},
        {"role": "assistant", "text": "Understood: on a Monday morning I ask before I move anything."}]}]
    assert rollout(tmp_path / "full")["past"][0]["messages"][0] == {
        "role": "user", "content": "never move a meeting on a monday morning without asking me first"}
    run(tmp_path / "said", "transcripts")
    assert seen[0][0][0] == "october-rule"
    # An agent whose memory keeps nothing does not have them either: they are memory, not data in an App.
    run(tmp_path / "none", "none")
    assert seen[0] == []
    assert main(["check", str(root)]) == 0
