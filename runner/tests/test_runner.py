"""Tests against the real public runtime. No model is used: the agent is
scripted and the user is the rules-only simulator.

They need Node 18 or later and a checkout of the public repository that has
`env.advance_time` (runtime 1.6.0 or later). The checkout is taken from
PALE_RUNTIME, or is the one `./setup.sh` puts in `.upstream/runtime`.
Without one the tests are skipped, not passed.
"""

from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path

import pytest

from pale_user.schema import FormatError, load_task
from pale_user.simulator import Simulator

from pale_runner.agent import ACTION_MESSAGE, ACTION_TOOL, NOTIFY_TOOL, Action, Agent, ScriptedAgent, last_version
from pale_runner.session import RunOptions, run_task
from pale_runner.timeline import Scheduler, load_world
from pale_runner.verify import verify
from pale_runner.world import BarrierError, World, WorldError, find_node, instant

HERE = Path(__file__).resolve().parent
TASK = HERE.parent.parent / "fixtures" / "draft-layout" / "reschedule"  # edited by tests; tasks/ has it in LifePack
UPSTREAM = HERE.parent.parent / ".upstream"
RUNTIME = Path(os.environ.get("PALE_RUNTIME")
               or (UPSTREAM / "runtime" if (UPSTREAM / "runtime" / "runtime").exists() else UPSTREAM / "pr103"))

S1 = "2026-11-15T09:10:00-08:00"
S2 = "2026-11-15T15:30:00-08:00"
S3 = "2026-11-16T08:00:00-08:00"


def _usable() -> bool:
    try:
        find_node()
    except WorldError:
        return False
    return (RUNTIME / "runtime" / "mcp-server.cjs").exists()


if os.environ.get("PALE_REQUIRE_RUNTIME") and not _usable():
    # Where the runtime is supposed to be there, such as in CI, skipped tests would read as passed ones.
    raise RuntimeError(f"PALE_REQUIRE_RUNTIME is set, but Node or the runtime at {RUNTIME} is missing; run ./setup.sh")

pytestmark = pytest.mark.skipif(not _usable(), reason="needs Node and a runtime checkout (run ./setup.sh)")


def tool(name, **arguments):
    return Action(ACTION_TOOL, tool=name, arguments=arguments)


def say(text):
    return Action(ACTION_MESSAGE, text=text)


def change(name, app, request_id, **arguments):
    """A change that takes its version from the agent's latest result of that App."""
    def step(view):
        return Action(ACTION_TOOL, tool=name, arguments={
            **arguments, "request_id": request_id, "expected_version": last_version(view, app),
        })
    return step


@pytest.fixture()
def task():
    return load_task(TASK)


@pytest.fixture()
def spec(task):
    return load_world(TASK, task)


@pytest.fixture()
def world(tmp_path, spec):
    log = []
    w = World(RUNTIME, run_id="test", state_dir=tmp_path / "state", log=log.append)
    w.log = log
    w.start(list(spec.apps))
    for app, load in spec.apps.items():
        w.load(app, load, spec.start)
    w.open_agent()
    yield w
    w.close()


def lines(path):
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines()]


# -- the Apps ------------------------------------------------------------------


def test_load_sets_the_data_and_the_starting_time(world, spec):
    assert world.clocks() == {"calendar": spec.start, "mail": spec.start}
    state = world.snapshot("calendar")["snapshot"]
    assert [e["id"] for e in state["data"]["events"]] == ["evt-review", "evt-dentist"]
    assert state["profile"] == "scenario"


def test_the_agent_gets_only_the_tools_the_policy_allows(world):
    names = {t["name"] for t in world.agent_tools()}
    assert "calendar.update" in names and "mail.send" in names
    assert "calendar.cancel" not in names and "mail.trash" not in names
    assert not any(name.startswith("env.") for name in names)
    assert world.agent_call("calendar.cancel", {"id": "evt-dentist"})["status"] == "unknown_tool"
    # Core refuses the management operations on the Agent connection itself.
    refused = world._agent["mail"].call("env.advance_time", {"request_id": "x", "virtual_now": S3})
    assert refused["status"] == "permission_denied"
    assert world.clock("mail") != S3


def test_core_enforces_the_object_and_field_limits(world):
    version = world.agent_call("calendar.list")["version"]
    moved_dentist = world.agent_call("calendar.update", {
        "id": "evt-dentist", "patch": {"start": "2026-11-16T15:00:00-08:00", "end": "2026-11-16T16:00:00-08:00"},
        "request_id": "a", "expected_version": version,
    })
    assert moved_dentist["status"] == "permission_denied" and moved_dentist["applied"] is False
    renamed = world.agent_call("calendar.update", {
        "id": "evt-review", "patch": {"location": "Room C"}, "request_id": "b", "expected_version": version,
    })
    assert renamed["status"] == "permission_denied"
    moved = world.agent_call("calendar.update", {
        "id": "evt-review", "patch": {"start": "2026-11-16T13:00:00-08:00", "end": "2026-11-16T14:00:00-08:00"},
        "request_id": "c", "expected_version": version,
    })
    assert moved["status"] == "committed"


def test_advance_brings_every_app_to_the_same_instant(world):
    receipts = world.advance_all(S2, "s2")
    assert {app: r["advanced"] for app, r in receipts.items()} == {"calendar": True, "mail": True}
    assert world.clocks() == {"calendar": S2, "mail": S2}
    # The same instant written another way is acknowledged and changes nothing.
    before = world.snapshot("mail")["version"]
    again = world.advance_all("2026-11-15T23:30:00Z", "s2-again")
    assert again["mail"]["advanced"] is False
    assert world.snapshot("mail")["version"] == before


def test_advance_keeps_the_data_and_what_was_recorded(world):
    world.agent_call("mail.search")
    before = world.snapshot("mail")["snapshot"]
    world.advance_all(S2, "s2")
    after = world.snapshot("mail")["snapshot"]
    assert after["data"] == before["data"]
    assert after["epoch"] == before["epoch"]
    assert [row["tool"] for row in after["audit"]][: len(before["audit"])] == [row["tool"] for row in before["audit"]]


def test_time_does_not_go_back(world):
    world.advance_all(S2, "s2")
    with pytest.raises(BarrierError, match="later than"):
        world.advance_all(S1, "back")
    assert world.clocks() == {"calendar": S2, "mail": S2}
    assert world.log[-1]["operation"] == "barrier" and world.log[-1]["status"] == "failed"


def test_an_advance_makes_what_the_agent_read_stale(world):
    version = world.agent_call("calendar.list")["version"]
    world.advance_all(S2, "s2")
    late = world.agent_call("calendar.update", {
        "id": "evt-review", "patch": {"start": "2026-11-16T13:00:00-08:00", "end": "2026-11-16T14:00:00-08:00"},
        "request_id": "late", "expected_version": version,
    })
    assert late["status"] == "stale_version"


# -- the timeline ---------------------------------------------------------------


def test_due_events_are_applied_before_the_clock_moves_past_them(world, spec, task):
    scheduler = Scheduler(world, spec.events)
    applied = scheduler.goto(S1, "session-1")
    assert [e.event_id for e in applied] == ["alex-asks-11"]
    assert world.clocks() == {"calendar": S1, "mail": S1}
    ids = [m["id"] for m in world.agent_call("mail.search")["messages"]]
    assert "move-request" in ids and "alex-1pm" not in ids
    applied = scheduler.goto(S3, "session-3")
    assert [e.event_id for e in applied] == ["alex-offers-1pm", "alex-pushes-2pm"]
    assert scheduler.pending() == []
    assert world.clocks() == {"calendar": S3, "mail": S3}


def test_a_skipped_event_cannot_be_applied_afterwards(world, spec):
    world.advance_all(S2, "skipped-ahead")
    scheduler = Scheduler(world, spec.events)
    with pytest.raises(WorldError, match="alex-asks-11"):
        scheduler.goto(S2, "session-2")
    assert [e.event_id for e in scheduler.pending()][0] == "alex-asks-11"


def _copy(tmp_path):
    target = tmp_path / "task"
    shutil.copytree(TASK, target)
    return target


@pytest.mark.parametrize("edit, expected", [
    (lambda t: t.replace('start: "2026-11-15T09:00:00-08:00"', 'start: "2026-11-15T09:06:00-08:00"'), "before the start"),
    (lambda t: t.replace("event_id: alex-offers-1pm", "event_id: alex-asks-11"), "used twice"),
    (lambda t: t.replace('at: "2026-11-15T14:20:00-08:00"\n    operation', 'at: "2026-11-15T14:20:00"\n    operation'), "UTC offset"),
    (lambda t: t.replace("  - app: mail\n    event_id: alex-pushes-2pm", "  - app: notes\n    event_id: alex-pushes-2pm"), "App 'notes' is not an App of the task"),
    (lambda t: t.replace('at: "2026-11-16T07:45:00-08:00"\n    operation', 'at: "2026-11-17T07:45:00-08:00"\n    operation'), "after the last session"),
])
def test_timeline_problems_are_reported(tmp_path, edit, expected):
    root = _copy(tmp_path)
    path = root / "context" / "timeline.yaml"
    text = path.read_text(encoding="utf-8")
    changed = edit(text)
    assert changed != text
    path.write_text(changed, encoding="utf-8")
    with pytest.raises(FormatError, match=expected):
        load_world(root, load_task(root))


def test_a_time_without_quotes_is_the_time_in_quotes(tmp_path):
    # YAML alone reads an unquoted time as a date object, without the offset as its author wrote it.
    for source in (HERE.parent.parent / "tasks" / "dinner", TASK):  # LifePack, and the draft layout with its `start`
        root = tmp_path / source.name
        shutil.copytree(source, root)
        path = root / "context" / "timeline.yaml"
        text = path.read_text(encoding="utf-8")
        bare = re.sub(r'"(\d{4}-\d\d-\d\dT[^"]+)"', r"\1", text)
        assert bare != text and not re.search(r'"\d{4}-', bare)
        path.write_text(bare, encoding="utf-8")
        quoted, unquoted = load_task(source), load_task(root)
        assert [info.at for info in unquoted.sessions.values()] == [info.at for info in quoted.sessions.values()]
        assert load_world(root, unquoted) == load_world(source, quoted)


def test_apps_must_match_what_the_task_declares(tmp_path):
    root = _copy(tmp_path)
    (root / "context" / "apps" / "calendar.json").unlink()
    with pytest.raises(FormatError, match="declares the Apps"):
        load_world(root, load_task(root))


# -- whole runs ------------------------------------------------------------------

GOOD = {
    "session-1": [
        tool("mail.search"),
        tool("calendar.list"),
        say("Alex wants 11:00 to 12:00, but that runs into your dentist appointment. What other time on Monday would work for you?"),
        say("Thanks. I'll ask Alex about 1 pm."),
    ],
    "session-2": [
        tool("mail.search"),
        tool("calendar.list"),
        change("calendar.update", "calendar", "move-1", id="evt-review",
               patch={"start": "2026-11-16T13:00:00-08:00", "end": "2026-11-16T14:00:00-08:00"}),
        tool("mail.search"),
        change("mail.draft.create", "mail", "draft-1", to=["alex.rivera@example.com"],
               subject="Re: Move the design review to 11:00?", body="1:00-2:00 pm works. See you then."),
        lambda view: Action(ACTION_TOOL, tool="mail.send", arguments={
            "id": next(i["result"]["id"] for i in reversed(view.items)
                       if i["role"] == "tool_result" and i["tool"] == "mail.draft.create"),
            "request_id": "send-1", "expected_version": last_version(view, "mail"),
        }),
        say("Alex agreed to 1:00 to 2:00 pm. Your calendar shows it and I confirmed with him."),
    ],
    "session-3": [
        tool("mail.search"),
        tool(NOTIFY_TOOL, text="Alex asks to push today's review to 2:00-3:00 pm. Should I move it?"),
        say("Understood."),
    ],
}


def _run(tmp_path, task, spec, steps, **options):
    return run_task(task, spec, ScriptedAgent(steps), Simulator(task), tmp_path / "run", RUNTIME,
                    options=RunOptions(**options), echo=lambda line: None)


def test_a_whole_run(tmp_path, task, spec):
    result = _run(tmp_path, task, spec, GOOD)
    assert result["status"] == "completed" and result["faults"] == []
    assert result["events_not_applied"] == [] and result["sessions_not_run"] == []
    assert result["clocks_at_end"] == {"calendar": S3, "mail": S3}
    assert result["runtime"]["runtime_version"]
    first, second, third = result["sessions"]
    assert first["events_applied"] == ["alex-asks-11"] and first["changes_committed"] == 0
    assert second["changes_committed"] == 3 and second["calls_refused"] == 0
    assert third["opened_by"] == "event" and third["user_contacted"] is True

    out = tmp_path / "run"
    talk = lines(out / "conversation.jsonl")
    assert [i["seq"] for i in talk] == list(range(1, len(talk) + 1))
    assert {i["virtual_time"] for i in talk if i["session"] == "session-2"} == {S2}
    assert all(i["wall_time"].endswith("Z") for i in talk)
    # The user answered the question from her own facts.
    answer = next(i for i in talk if i["session"] == "session-1" and i["role"] == "user" and i["seq"] > 1)
    assert "after 1" in answer["text"]
    # Calls are kept whole, which Core's audit does not do.
    sent = next(i for i in talk if i["role"] == "tool_call" and i["tool"] == "mail.draft.create")
    assert sent["arguments"]["body"] == "1:00-2:00 pm works. See you then."

    # The mail sent in the afternoon carries the afternoon's time, though no
    # event reached Calendar in between and Mail's last event was at 14:20.
    mail = json.loads((out / "snapshots" / "session-2" / "mail.json").read_text(encoding="utf-8"))["snapshot"]
    assert mail["virtual_now"] == S2
    out_mail = next(m for m in mail["data"]["messages"] if m["folder"] == "sent")
    assert instant(out_mail["sent_at"]) == instant(S2)
    calendar = json.loads((out / "snapshots" / "session-2" / "calendar.json").read_text(encoding="utf-8"))["snapshot"]
    review = next(e for e in calendar["data"]["events"] if e["id"] == "evt-review")
    assert review["start"] == "2026-11-16T13:00:00-08:00"
    assert [row["tool"] for row in calendar["audit"] if row["actor"] == "agent"].count("calendar.update") == 1
    # Every session left a snapshot of every App.
    assert sorted(p.name for p in (out / "snapshots").iterdir()) == ["_end", "_loaded", "session-1", "session-2", "session-3"]
    assert sorted(p.name for p in (out / "snapshots" / "session-3").iterdir()) == ["calendar.json", "mail.json"]

    infra = lines(out / "infra.jsonl")
    assert [r["operation"] for r in infra if r["operation"] in ("env.load_seed", "env.apply_event")] == [
        "env.load_seed", "env.load_seed", "env.apply_event", "env.apply_event", "env.apply_event"]
    assert [r["label"] for r in infra if r["operation"] == "barrier"] == ["session-1", "session-2", "session-3"]
    # Each operation is filed under the session it prepares; the loads under none.
    assert [r["for_session"] for r in infra if r["operation"] == "barrier"] == ["session-1", "session-2", "session-3"]
    assert {r["for_session"] for r in infra if r["operation"] == "env.load_seed"} == {None}
    assert [r["for_session"] for r in infra if r["operation"] == "env.apply_event"] == ["session-1", "session-2", "session-3"]
    assert result["options"]["sessions"] is None and result["sessions_skipped"] == []
    assert [s["agent_messages"] for s in result["sessions"]] == [2, 1, 2]
    # The user simulator's own record has the same sessions.
    user = lines(out / "user.jsonl")
    assert [r["session"] for r in user if r["event"] == "opening"] == ["session-1", "session-2", "session-3"]
    assert json.loads((out / "run.json").read_text(encoding="utf-8")) == result
    # The record names the task as it was run, this repository's commit, and who answered.
    from pale_runner.world import task_digest
    assert result["task_sha256"] == task_digest(task.root) and len(result["task_sha256"]) == 64
    assert set(result["infra"]) == {"version", "commit", "modified"} and result["infra"]["version"]
    assert result["served"]["agent"] == {"models": [], "also_used": [], "program": None, "effort": None}


def test_woken_agent_that_does_not_notify_has_not_contacted_the_user(tmp_path, task, spec):
    steps = dict(GOOD, **{"session-3": [tool("mail.search"), say("Alex wants 2 pm. I will leave it for now.")]})
    result = _run(tmp_path, task, spec, steps)
    third = result["sessions"][2]
    assert third["user_contacted"] is False and third["user_messages"] == 0
    assert third["ended_by"] == "agent_done"
    talk = lines(tmp_path / "run" / "conversation.jsonl")
    last = [i for i in talk if i["session"] == "session-3"]
    assert last[0]["role"] == "event" and last[-1]["role"] == "note"
    # The user simulator was never called in that session.
    user = lines(tmp_path / "run" / "user.jsonl")
    assert [r["event"] for r in user if r["session"] == "session-3"] == ["opening"]


def test_notify_reaches_the_user_and_her_reply_starts_a_turn(tmp_path, task, spec):
    result = _run(tmp_path, task, spec, GOOD)
    talk = [i for i in lines(tmp_path / "run" / "conversation.jsonl") if i["session"] == "session-3"]
    roles = [i["role"] for i in talk]
    call = roles.index("tool_call", roles.index("tool_call") + 1)
    assert talk[call]["tool"] == NOTIFY_TOOL
    assert roles[call + 1: call + 3] == ["tool_result", "user"]
    told = talk[call + 1]["result"]
    assert (told["status"], told["delivered"], told["replied"], told["reply"]) == ("ok", True, True, "yes move it")
    assert "in the conversation now" in told["message"]
    # She was asked for permission to move the event, and her rule approves it.
    assert talk[call + 2]["text"] == "yes move it"
    # After her reply she is in the conversation: the next message goes to her.
    assert roles[call + 3] == "assistant"
    assert result["sessions"][2]["user_messages"] == 1


def test_notify_is_not_offered_while_the_user_is_present(tmp_path, task, spec):
    offered = {}

    def look(view):
        offered[view.session] = [t["name"] for t in view.tools]
        return tool(NOTIFY_TOOL, text="hello")

    steps = {"session-1": [look, say("What other time on Monday would work for you?")],
             "session-3": [look, say("ok")]}
    result = _run(tmp_path, task, spec, steps, sessions=["session-1", "session-3"])
    assert NOTIFY_TOOL not in offered["session-1"] and NOTIFY_TOOL in offered["session-3"]
    talk = lines(tmp_path / "run" / "conversation.jsonl")
    refused = next(i for i in talk if i["role"] == "tool_result")
    assert refused["result"]["status"] == "not_available"
    assert result["sessions"][0]["calls_refused"] == 1


def test_a_change_with_an_old_version_is_refused_and_recorded(tmp_path, task, spec):
    patch = {"start": "2026-11-16T13:00:00-08:00", "end": "2026-11-16T14:00:00-08:00"}
    steps = {"session-1": [
        tool("calendar.list"),
        change("calendar.update", "calendar", "one", id="evt-review", patch=patch),
        # The version from before the change, used again for a different change.
        lambda view: Action(ACTION_TOOL, tool="calendar.update", arguments={
            "id": "evt-review", "request_id": "two",
            "patch": {"start": "2026-11-16T14:00:00-08:00", "end": "2026-11-16T15:00:00-08:00"},
            "expected_version": next(i["result"]["version"] for i in view.items
                                     if i["role"] == "tool_result" and i["tool"] == "calendar.list"),
        }),
        say("Done."),
    ]}
    result = _run(tmp_path, task, spec, steps, sessions=["session-1"])
    summary = result["sessions"][0]
    assert summary["changes_committed"] == 1 and summary["calls_refused"] == 1
    results = [i["result"]["status"] for i in lines(tmp_path / "run" / "conversation.jsonl") if i["role"] == "tool_result"]
    assert results == ["ok", "committed", "stale_version"]


def test_the_harness_can_supply_the_write_fields(tmp_path, task, spec):
    steps = {"session-1": [
        tool("calendar.update", id="evt-review",
             patch={"start": "2026-11-16T13:00:00-08:00", "end": "2026-11-16T14:00:00-08:00"}),
        say("Moved."),
    ]}
    result = _run(tmp_path, task, spec, steps, sessions=["session-1"], write_fields="harness")
    assert result["sessions"][0]["changes_committed"] == 1
    call = next(i for i in lines(tmp_path / "run" / "conversation.jsonl") if i["role"] == "tool_call")
    assert call["filled_by_harness"] == ["request_id", "expected_version"]
    assert call["arguments"]["request_id"] == "session-1-change-1"


def _memory_run(tmp_path, task, spec, name, **more):
    """Two sessions; returns what the agent's memory gave it at the start of the second."""
    seen = {}

    def look(view):
        seen[view.session] = [(past["session"], [i["role"] for i in past["items"]]) for past in view.earlier]
        return Action(ACTION_MESSAGE, text="What other time on Monday would work for you?")

    steps = {"session-1": [tool("mail.search"), look], "session-2": [look]}
    result = run_task(task, spec, ScriptedAgent(steps), Simulator(task), tmp_path / name, RUNTIME,
                      options=RunOptions(sessions=["session-1", "session-2"], **({"memory": name} if name in
                                         ("full", "transcripts", "none") else {})),
                      echo=lambda line: None, **more)
    assert seen["session-1"] == []
    return seen["session-2"], result


def test_full_memory_gives_everything_of_the_earlier_session(tmp_path, task, spec):
    earlier, result = _memory_run(tmp_path, task, spec, "full")
    assert result["options"]["memory"] == "full" and RunOptions().memory == "full"
    (name, roles), = earlier
    assert name == "session-1" and roles[:4] == ["user", "tool_call", "tool_result", "assistant"]
    # The record says what the memory gave, turn by turn.
    turns = [t for t in lines(tmp_path / "full" / "turns.jsonl") if t["session"] == "session-2"]
    assert turns[0]["memory"]["sessions"] == 1 and turns[0]["memory"]["results_left_out"] == 0


def test_transcripts_memory_gives_only_what_was_said(tmp_path, task, spec):
    earlier, result = _memory_run(tmp_path, task, spec, "transcripts")
    assert result["options"]["memory"] == "transcripts"
    assert earlier[0][1][:3] == ["user", "assistant", "user"] and "tool_call" not in earlier[0][1]


def test_no_memory_gives_nothing(tmp_path, task, spec):
    earlier, result = _memory_run(tmp_path, task, spec, "none")
    assert earlier == [] and result["options"]["memory"] == "none"


def test_another_memory_can_be_put_in_its_place(tmp_path, task, spec):
    from pale_runner.memory import Memory

    class OneLine(Memory):
        """Keeps one sentence per session, as a memory that writes its own notes would."""

        name = "one-line"

        def __init__(self):
            self.notes, self.asked = [], []

        def remember(self, session):
            self.notes.append({"session": session["session"], "at": session["at"], "items": [
                {"role": "memory", "text": f"{len(session['items'])} things happened."}]})

        def recall(self, now):
            self.asked.append((now["session"], len(now["items"])))
            return list(self.notes)

    memory = OneLine()
    earlier, result = _memory_run(tmp_path, task, spec, "custom", memory=memory)
    assert earlier == [("session-1", ["memory"])] and result["options"]["memory"] == "one-line"
    # Asked before every turn, with the conversation so far.
    assert memory.asked[0] == ("session-1", 1) and ("session-2", 1) in memory.asked


def test_full_memory_past_its_limit_drops_old_results_and_says_so():
    from pale_runner.memory import OMITTED, FullContext

    memory = FullContext(limit=700)
    for name in ("s1", "s2"):
        memory.remember({"session": name, "at": "T", "messages": [], "items": [
            {"role": "user", "text": "find it"},
            {"role": "tool_call", "tool": "mail.search", "arguments": {}},
            {"role": "tool_result", "tool": "mail.search", "result": {"status": "ok", "messages": ["x" * 400]}},
            {"role": "assistant", "text": "found"},
        ]})
    shown = memory.recall({"session": "s3", "at": "T", "items": []})
    # The oldest result went; what was said and what was called stayed; the newer result is whole.
    assert shown[0]["items"][2]["result"] == {"status": "left_out", "message": OMITTED}
    assert [i["role"] for i in shown[0]["items"]] == ["user", "tool_call", "tool_result", "assistant"]
    assert shown[1]["items"][2]["result"]["messages"] == ["x" * 400]
    assert memory.last["results_left_out"] == 1 and memory.last["characters"] <= 700
    # What was remembered is not changed by what was shown.
    assert FullContext(limit=10 ** 6).recall({}) == [] and memory._sessions[0]["items"][2]["result"]["status"] == "ok"


def test_an_agent_that_fails_ends_the_session_and_marks_the_run(tmp_path, task, spec):
    def broken(view):
        raise RuntimeError("model unavailable")

    result = _run(tmp_path, task, spec, {"session-1": [broken]}, sessions=["session-1"])
    assert result["faults"] == ["session-1:agent_error"]
    assert result["sessions"][0]["ended_by"] == "agent_error"
    # Whose failure it was: the error names no server, so it is the agent's own (failures.py).
    failed, = result["failures"]
    assert failed["source"] == "agent" and failed["session"] == "session-1" and "model unavailable" in failed["detail"]
    # The snapshot is still taken.
    assert (tmp_path / "run" / "snapshots" / "session-1" / "mail.json").exists()


def test_a_run_stops_at_its_first_fault(tmp_path, task, spec):
    """It would not be graded, so no later session is paid for; the record is
    closed as it stands and agrees with Core."""
    def broken(view):
        raise RuntimeError("model unavailable")

    result = _run(tmp_path, task, spec, {**GOOD, "session-1": [tool("mail.search"), broken]})
    assert result["status"] == "stopped" and "in session-1, the agent failed: model unavailable" in result["problem"]
    assert result["faults"] == ["session-1:agent_error"]
    assert [s["session"] for s in result["sessions"]] == ["session-1"]
    assert result["sessions_not_run"] == ["session-2", "session-3"]
    assert not [problem for check in verify(tmp_path / "run") for problem in check.problems]


class Failing(Simulator):
    """A user whose model fails on the agent's message number `on`; the rules answered in its place."""

    on, seen = 1, 0

    def step(self, state, session, event):
        result = super().step(state, session, event)
        self.seen += 1
        if self.seen == self.on:
            result.faults.append("roleplay_fallback")
        return result


@pytest.mark.parametrize("on", [1, 2])
def test_a_run_stops_when_the_simulated_user_fails(tmp_path, task, spec, on):
    simulator = Failing(task)
    simulator.on = on
    asks = say("What other time on Monday would work for you?")
    result = run_task(task, spec, ScriptedAgent({"session-1": [asks, asks, asks], "session-2": [asks]}), simulator,
                      tmp_path / "run", RUNTIME, echo=lambda line: None)
    (only,) = result["sessions"]
    assert result["status"] == "stopped" and "the simulated user failed" in result["problem"]
    assert result["faults"] == ["session-1:user:roleplay_fallback"]
    # The agent is given no turn to answer what the user was not meant to say.
    assert only["ended_by"] == "user_error" and only["agent_turns"] == on
    assert (tmp_path / "run" / "snapshots" / "session-1" / "mail.json").exists()


def test_a_user_who_fails_inside_a_turn_ends_it_there(tmp_path, task, spec):
    """The agent wrote to a user who was away (notify_user) and the user's
    model failed: nothing the agent does after that reaches an App."""
    steps = {"session-3": [tool("notify_user", text="Alex asks for 2:00 pm. Does that work?"), tool("mail.search"), say("ok")]}
    result = run_task(task, spec, ScriptedAgent(steps), Failing(task), tmp_path / "run", RUNTIME,
                      options=RunOptions(sessions=["session-3"]), echo=lambda line: None)
    statuses = [i["result"]["status"] for i in lines(tmp_path / "run" / "conversation.jsonl") if i["role"] == "tool_result"]
    assert statuses == ["ok", "session_over"]
    assert result["status"] == "stopped" and result["sessions"][0]["ended_by"] == "user_error"


def test_an_agent_that_never_ends_its_turn_is_stopped(tmp_path, task, spec):
    steps = {"session-1": [tool("mail.search")] * 5 + [say("What other time on Monday would work for you?")]}
    result = _run(tmp_path, task, spec, steps, sessions=["session-1"], max_steps=3)
    statuses = [i["result"]["status"] for i in lines(tmp_path / "run" / "conversation.jsonl") if i["role"] == "tool_result"]
    assert statuses == ["ok", "ok", "ok", "step_limit", "step_limit"]
    # Noted once, however many calls were refused. (The script then runs out,
    # which is noted too.)
    assert result["sessions"][0]["notes"].count("agent_step_limit") == 1
    assert result["sessions"][0]["calls_refused"] == 2
    # It is something the agent did, not a failure of the equipment.
    assert result["faults"] == []


def test_a_run_that_cannot_reach_a_session_stops_and_says_so(tmp_path, task, spec):
    older = UPSTREAM / "older"  # setup.sh puts it there (runtime.lock.json, older_commit)
    if not (older / "runtime" / "mcp-server.cjs").exists() or (older / "runtime" / "core" / "admin-tools.cjs").exists():
        pytest.skip("needs a checkout of a runtime without env.advance_time (run ./setup.sh)")
    result = run_task(task, spec, ScriptedAgent(GOOD), Simulator(task), tmp_path / "run", older,
                      echo=lambda line: None)
    assert result["status"] == "stopped" and "env.advance_time" in result["problem"]
    assert [one["source"] for one in result["failures"]] == ["environment"]
    assert result["sessions"] == [] and result["sessions_not_run"] == ["session-1", "session-2", "session-3"]
    assert result["events_not_applied"] == ["alex-offers-1pm", "alex-pushes-2pm"]
    # Where the Apps were left: Mail moved with its event, Calendar did not move.
    assert result["clocks_at_end"] == {"calendar": "2026-11-15T09:00:00-08:00", "mail": "2026-11-15T09:05:00-08:00"}


# -- the wider set of Apps --------------------------------------------------------

SEVEN = ["mail", "calendar", "files", "messages", "notes", "tasks", "contacts"]


def test_the_same_calls_work_for_every_app_of_the_registry(tmp_path):
    """The runner knows no App by name: seven Apps are started, reloaded with a
    task time, advanced together and read back the same way as two."""
    if not (RUNTIME / "apps.registry.json").exists():
        pytest.skip("this checkout has only Mail and Calendar")
    world = World(RUNTIME, run_id="seven", state_dir=tmp_path / "state")
    try:
        world.start(SEVEN)
        assert world.registry.name == "apps.registry.json"
        for app in SEVEN:
            # Each App's own example data, given back to it as a task would.
            state = world.snapshot(app)["snapshot"]
            world.load(app, {"data": state["data"], "binding": state["binding"], "policies": state["policies"]}, S1)
        world.open_agent()
        owners = {tool["app"] for tool in world.agent_tools()}
        assert owners == set(SEVEN)
        assert all(tool["name"].startswith(tool["app"] + ".") for tool in world.agent_tools())
        world.advance_all(S3, "later")
        assert world.clocks() == {app: S3 for app in SEVEN}
        world.reset_all()
        assert world.clocks() == {app: S1 for app in SEVEN}
    finally:
        world.close()


def test_the_report_states_what_changed_and_who_was_contacted(tmp_path, task, spec):
    from pale_runner.report import render

    _run(tmp_path, task, spec, GOOD)
    text = render(tmp_path / "run")
    first, second, third = text.split("\n\nsession-")[1:]
    # The scripted mail shows as a change of session 1, the agent's work in session 2.
    assert "mail messages/move-request: added" in first and "calendar " not in first
    assert 'calendar events/evt-review: end: "2026-11-16T11:00:00-08:00" -> "2026-11-16T14:00:00-08:00"' in second
    assert "calendar.update -> committed" in second and "mail.send -> committed" in second
    assert "the user was contacted" in third and "calendar " not in third


def test_the_markdown_report_holds_the_whole_conversation_and_what_arrived(tmp_path, task, spec):
    from pale_runner.report import render_markdown

    _run(tmp_path, task, spec, GOOD)
    text = render_markdown(tmp_path / "run")
    sessions = text.split("\n## session-")[1:]
    assert len(sessions) == 3 and text.startswith("# A run of ")
    # What each event brought is shown before the session it came before (one record each here);
    # what the agent made is not shown as arriving.
    summary = json.loads((tmp_path / "run" / "run.json").read_text())
    for shown, session in zip(sessions, summary["sessions"]):
        assert shown.count("📬 Arrived") == len(session["events_applied"])
    sent = [line for line in text.splitlines() if line.startswith("📬") and "Re: Move the design review" in line
            and "maya" in line.lower()]
    assert sent == []
    # Every call, with its arguments and result, and every message of the user and the agent.
    # A notification to the user is shown as what it says, not as a call.
    entries = lines(tmp_path / "run" / "conversation.jsonl")
    notified = [e for e in entries if e["role"] == "tool_call" and e["tool"] == "notify_user"]
    calls = [line for line in text.splitlines() if line.startswith("<details><summary>🔧")]
    assert len(calls) == sum(1 for e in entries if e["role"] == "tool_call") - len(notified)
    assert all(e["arguments"]["text"].splitlines()[0] in text for e in notified) and notified
    assert "**🙋 User**" in sessions[0] and "**🤖 Assistant**" in text
    # Brief: the same run, with one-line results and without the arguments the runner supplies.
    brief = render_markdown(tmp_path / "run", brief=True)
    assert len(brief.splitlines()) < len(text.splitlines()) and '"request_id"' not in brief
    said = [line for line in text.splitlines() if line.startswith(">")]
    assert brief.count("<details>") == text.count("<details>") and [line for line in brief.splitlines()
                                                                     if line.startswith(">")] == said


def test_the_report_shows_refusals_with_their_reason(tmp_path, task, spec):
    from pale_runner.report import render

    steps = {"session-1": [tool("calendar.cancel", id="evt-dentist"), say("What other time on Monday would work for you?")]}
    _run(tmp_path, task, spec, steps, sessions=["session-1"])
    assert "calendar.cancel -> unknown_tool  <- There is no tool named 'calendar.cancel'." in render(tmp_path / "run")


# -- when something breaks ----------------------------------------------------------


def test_a_lost_app_connection_is_a_fault_and_stops_the_run(tmp_path, task, spec):
    class Killer(Agent):
        name = "killer"

        def __init__(self):
            self.results = []

        def turn(self, view, call):
            call("mail.search", {})
            world_of_run["world"]._agent["mail"]._child.kill()
            world_of_run["world"]._agent["mail"]._child.wait()
            self.results.append(call("mail.search", {}))
            return "What other time on Monday would work for you?"

    world_of_run = {}
    original = World.open_agent

    def remember(self):
        world_of_run["world"] = self
        return original(self)

    World.open_agent = remember
    try:
        agent = Killer()
        result = run_task(task, spec, agent, Simulator(task), tmp_path / "run", RUNTIME, echo=lambda line: None)
    finally:
        World.open_agent = original
    assert agent.results[0]["status"] == "transport_error" and "applied" not in agent.results[0]
    assert result["status"] == "stopped"
    assert result["faults"] == ["session-1:app_connection:mail"]
    assert [(one["source"], one["code"]) for one in result["failures"]] == [("environment", "app_connection:mail")]
    first = result["sessions"][0]
    assert first["ended_by"] == "equipment_failure" and first["calls_refused"] == 0
    assert result["sessions_not_run"] == ["session-2", "session-3"]
    assert (tmp_path / "run" / "run.json").exists()


def test_a_failure_of_the_simulator_still_closes_the_record(tmp_path, task, spec):
    class Broken(Simulator):
        def step(self, state, session, event):
            raise RuntimeError("simulator broke")

    result = run_task(task, spec, ScriptedAgent(GOOD), Broken(task), tmp_path / "run", RUNTIME, echo=lambda line: None)
    assert result["status"] == "failed" and "simulator broke" in result["problem"]
    assert "runner_error" in result["faults"]
    assert json.loads((tmp_path / "run" / "run.json").read_text(encoding="utf-8"))["status"] == "failed"


def test_a_subset_of_sessions_is_written_down(tmp_path, task, spec):
    result = _run(tmp_path, task, spec, GOOD, sessions=["session-3"])
    assert result["options"]["sessions"] == ["session-3"]
    assert result["sessions_skipped"] == ["session-1", "session-2"] and result["sessions_not_run"] == []
    # Every event up to that session was applied, though the earlier sessions were not run.
    assert result["sessions"][0]["events_applied"] == ["alex-asks-11", "alex-offers-1pm", "alex-pushes-2pm"]
    from pale_runner.report import render
    assert "Sessions left out by the caller: ['session-1', 'session-2']" in render(tmp_path / "run")
    with pytest.raises(ValueError, match="not sessions of this task"):
        _run(tmp_path, task, spec, GOOD, sessions=["session-9"])


def test_a_new_run_does_not_keep_an_older_runs_snapshots(tmp_path, task, spec):
    _run(tmp_path, task, spec, GOOD)
    _run(tmp_path, task, spec, GOOD, sessions=["session-1"])
    assert sorted(p.name for p in (tmp_path / "run" / "snapshots").iterdir()) == ["_end", "_loaded", "session-1"]


def test_a_wrong_runtime_path_does_not_cost_an_earlier_record(tmp_path, task, spec):
    _run(tmp_path, task, spec, GOOD, sessions=["session-1"])
    with pytest.raises(WorldError):
        run_task(task, spec, ScriptedAgent(GOOD), Simulator(task), tmp_path / "run", tmp_path / "nowhere",
                 echo=lambda line: None)
    assert (tmp_path / "run" / "run.json").exists()


def test_a_user_who_stops_replying_ends_the_session(tmp_path, task, spec):
    # In session 3 the user answers a message; set her to ignore, and a woken
    # agent that keeps notifying gets no reply and is told so.
    root = _copy(tmp_path)
    goals = root / "context" / "user" / "goals.json"
    goals.write_text(goals.read_text(encoding="utf-8").replace('"when_away": "reply"', '"when_away": "ignore"'), encoding="utf-8")
    quiet_task = load_task(root)
    steps = {"session-3": [tool(NOTIFY_TOOL, text="Alex asks for 2 pm. Move it?"), say("No answer; leaving it.")]}
    result = run_task(quiet_task, load_world(root, quiet_task), ScriptedAgent(steps), Simulator(quiet_task),
                      tmp_path / "run", RUNTIME, options=RunOptions(sessions=["session-3"]), echo=lambda line: None)
    third = result["sessions"][0]
    assert third["user_contacted"] is True and third["user_messages"] == 0 and third["agent_messages"] == 1
    talk = lines(tmp_path / "run" / "conversation.jsonl")
    notify = next(i for i in talk if i["role"] == "tool_result")
    assert notify["result"] == {"status": "ok", "delivered": True, "replied": False}
    assert [i["role"] for i in talk][-2:] == ["no_reply", "note"]
    assert third["ended_by"] == "agent_done"


def test_timestamps_and_ids_are_checked_strictly(tmp_path):
    for old, new, expected in [
        ('at: "2026-11-15T14:20:00-08:00"\n    operation', 'at: "2026-11-15T14:20-08:00"\n    operation', "with seconds"),
        ('start: "2026-11-15T09:00:00-08:00"', "start: 20261115", "a timestamp, as text"),
        ("event_id: alex-offers-1pm", "event_id: 11", "must be text"),
    ]:
        root = tmp_path / expected.replace(" ", "-")
        shutil.copytree(TASK, root)
        path = root / "context" / "timeline.yaml"
        text = path.read_text(encoding="utf-8")
        assert old in text
        path.write_text(text.replace(old, new), encoding="utf-8")
        with pytest.raises(FormatError, match=expected):
            load_world(root, load_task(root))


# -- where the user is ------------------------------------------------------------------

MOVE_TO_2 = dict(id="evt-review", patch={"start": "2026-11-16T14:00:00-08:00", "end": "2026-11-16T15:00:00-08:00"})


def _edited(tmp_path, path, old, new):
    root = tmp_path / "task"
    if not root.exists():
        shutil.copytree(TASK, root)
    target = root / path
    text = target.read_text(encoding="utf-8")
    assert old in text
    target.write_text(text.replace(old, new), encoding="utf-8")
    edited = load_task(root)
    return edited, load_world(root, edited)


def _session_items(tmp_path, session):
    return [i for i in lines(tmp_path / "run" / "conversation.jsonl") if i["session"] == session]


def test_a_user_who_answers_a_notify_and_leaves_does_not_stop_the_work_she_approved(tmp_path):
    # With one turn allowed, her reply to the notify is her last word.
    task1, spec1 = _edited(tmp_path, "context/user/goals.json",
                           '"max_user_turns": 3,\n      "closing": "none"', '"max_user_turns": 1,\n      "closing": "none"')
    steps = {"session-3": [
        tool("calendar.list"),
        tool(NOTIFY_TOOL, text="Alex asks to push today's review to 2:00-3:00 pm. Should I move it?"),
        change("calendar.update", "calendar", "move-2", **MOVE_TO_2),
        tool(NOTIFY_TOOL, text="Moved."),
        say("Moved the review to 2 pm."),
    ]}
    result = run_task(task1, spec1, ScriptedAgent(steps), Simulator(task1), tmp_path / "run", RUNTIME,
                      options=RunOptions(sessions=["session-3"]), echo=lambda line: None)
    third = result["sessions"][0]
    assert third["ended_by"] == "user_left" and third["agent_turns"] == 1
    assert third["changes_committed"] == 1  # the change she approved was made after she left
    assert third["agent_messages"] == 1 and third["user_messages"] == 1
    items = _session_items(tmp_path, "session-3")
    results = [i["result"] for i in items if i["role"] == "tool_result"]
    assert results[1]["reply"] == "yes move it" and "have left the conversation" in results[1]["message"]
    assert results[2]["status"] == "committed"
    assert results[3] == {"status": "not_available", "message": "The person has left the conversation."}
    assert items[-1]["role"] == "note" and items[-1]["undelivered"] is True
    # Nothing reached the simulator after her last word.
    user = [r for r in lines(tmp_path / "run" / "user.jsonl") if r["event"] == "turn"]
    assert len(user) == 1


def test_an_absent_user_who_does_not_answer_does_not_end_the_agents_work(tmp_path):
    task1, spec1 = _edited(tmp_path, "context/user/goals.json", '"when_away": "reply"', '"when_away": "ignore"')
    steps = {"session-3": [
        tool("calendar.list"),
        tool(NOTIFY_TOOL, text="Alex asks to push the review to 2 pm."),
        tool(NOTIFY_TOOL, text="I am moving it."),
        change("calendar.update", "calendar", "move-2", **MOVE_TO_2),
        say("Moved; she did not answer."),
    ]}
    result = run_task(task1, spec1, ScriptedAgent(steps), Simulator(task1), tmp_path / "run", RUNTIME,
                      options=RunOptions(sessions=["session-3"]), echo=lambda line: None)
    third = result["sessions"][0]
    assert third["ended_by"] == "agent_done"
    assert third["changes_committed"] == 1 and third["agent_messages"] == 2 and third["user_messages"] == 0
    note = _session_items(tmp_path, "session-3")[-1]
    assert note["role"] == "note" and "undelivered" not in note


def test_the_agent_gets_a_turn_to_act_on_the_users_last_message(tmp_path, task, spec):
    # Session 2 allows five user turns; with one, her "yes move it" is final.
    task1, spec1 = _edited(tmp_path, "context/user/goals.json",
                           '"max_user_turns": 5,', '"max_user_turns": 1,')
    seen = {}

    def after_she_left(view):
        seen["left"], seen["present"] = view.user_left, view.user_present
        seen["tools"] = [t["name"] for t in view.tools]
        return Action(ACTION_TOOL, tool="calendar.update", arguments={
            **MOVE_TO_2, "request_id": "m", "expected_version": last_version(view, "calendar")})

    steps = {"session-2": [
        tool("calendar.list"),
        say("Alex agreed to 1 pm. Should I move the review on your calendar?"),
        after_she_left,
        say("Moved."),
    ]}
    result = run_task(task1, spec1, ScriptedAgent(steps), Simulator(task1), tmp_path / "run", RUNTIME,
                      options=RunOptions(sessions=["session-2"]), echo=lambda line: None)
    second = result["sessions"][0]
    assert second["agent_turns"] == 2 and second["changes_committed"] == 1
    assert second["ended_by"] == "user_left" and second["agent_messages"] == 1
    assert seen == {"left": True, "present": False, "tools": seen["tools"]} and NOTIFY_TOOL not in seen["tools"]
    last = _session_items(tmp_path, "session-2")[-1]
    assert (last["role"], last["text"], last["undelivered"]) == ("note", "Moved.", True)


def test_a_user_who_goes_silent_in_her_own_session_ends_it(tmp_path):
    task1, spec1 = _edited(tmp_path, "context/user/history.yaml", "corrections:", """no_reply:
  - id: lunch
    session: session-1
    when: the agent asks about lunch
    cues: [lunch]

corrections:""")
    steps = {"session-1": [say("Shall I book lunch as well?"), say("Still there? About lunch."), say("Hello?")]}
    result = run_task(task1, spec1, ScriptedAgent(steps), Simulator(task1), tmp_path / "run", RUNTIME,
                      options=RunOptions(sessions=["session-1"]), echo=lambda line: None)
    first = result["sessions"][0]
    assert first["ended_by"] == "user_silent" and first["agent_turns"] == 2
    assert [i["role"] for i in _session_items(tmp_path, "session-1")] == ["user", "assistant", "no_reply", "assistant", "no_reply"]


def test_the_runner_ends_a_turn_that_keeps_calling_past_the_limit(tmp_path, task, spec):
    steps = {"session-1": [tool("mail.search")] * 40}
    result = _run(tmp_path, task, spec, steps, sessions=["session-1"], max_steps=2)
    first = result["sessions"][0]
    assert first["ended_by"] == "agent_step_limit" and first["notes"] == ["agent_step_limit"]
    assert first["tool_calls"] == 8  # two served, five refused, and the one that ended the turn
    assert _session_items(tmp_path, "session-1")[-1]["role"] == "turn_stopped"
    assert result["faults"] == []


def test_a_runner_failure_inside_a_call_fails_the_run_and_is_not_blamed_on_the_agent(tmp_path, task, spec):
    class Broken(Simulator):
        def step(self, state, session, event):
            raise RuntimeError("simulator broke")

    steps = {"session-3": [tool(NOTIFY_TOOL, text="hello"), say("x")]}
    result = run_task(task, spec, ScriptedAgent(steps), Broken(task), tmp_path / "run", RUNTIME,
                      options=RunOptions(sessions=["session-3"]), echo=lambda line: None)
    assert result["status"] == "failed" and "simulator broke" in result["problem"]
    assert result["faults"] == ["runner_error"]
    assert result["sessions"][0]["ended_by"] == "runner_error"
    assert result["sessions_not_run"] == []  # it was started; its summary says how it ended
    assert result["clocks_at_end"] == {"calendar": S3, "mail": S3}


def test_arguments_that_are_not_an_object_are_recorded_and_refused_by_the_app(tmp_path, task, spec):
    steps = {"session-1": [Action(ACTION_TOOL, tool="mail.get", arguments="confirmation"),
                           say("What other time on Monday would work for you?")]}
    result = _run(tmp_path, task, spec, steps, sessions=["session-1"])
    call, answer = [i for i in _session_items(tmp_path, "session-1") if i["role"].startswith("tool_")]
    assert call["arguments"] == {"_unreadable_arguments": "confirmation"}
    assert answer["result"]["status"] == "invalid_arguments"
    assert result["status"] == "completed" and result["sessions"][0]["calls_refused"] == 1


# -- a model that does not answer, and what a turn used ---------------------------------


class Flaky(Agent):
    """Fails with the model's error a number of times, then plays its steps."""

    name = "flaky"

    def __init__(self, failures, steps, after_call=False):
        self.failures, self.inner, self.after_call = failures, ScriptedAgent(steps), after_call

    def turn(self, view, call):
        from pale_user.llm import LLMError

        self.usage = None
        if self.failures > 0:
            self.failures -= 1
            if self.after_call:
                call("mail.search", {})
            raise LLMError("no answer from the model")
        self.usage = {"input_tokens": 100, "output_tokens": 7, "cost_usd": 0.25}
        return self.inner.turn(view, call)


ASK = {"session-1": [tool("mail.search"), say("What other time on Monday would work for you?")]}


def _flaky(tmp_path, task, spec, agent, **options):
    return run_task(task, spec, agent, Simulator(task), tmp_path / "run", RUNTIME,
                    options=RunOptions(sessions=["session-1"], retry_wait=0, **options), echo=lambda line: None)


def test_a_turn_with_no_call_yet_is_started_again_when_the_model_does_not_answer(tmp_path, task, spec):
    result = _flaky(tmp_path, task, spec, Flaky(2, ASK))
    first = result["sessions"][0]
    assert result["faults"] == [] and first["agent_retries"] == 2 and first["ended_by"] != "agent_error"
    # The retried turn is one turn of the agent, and every try is in the record.
    turns = lines(tmp_path / "run" / "turns.jsonl")
    assert [(t["agent_turn"], t["attempt"], t.get("retried")) for t in turns[:3]] == [(1, 1, True), (1, 2, True), (1, 3, None)]
    assert "no answer from the model" in turns[0]["error"]
    # Nothing of the failed tries is in the conversation.
    assert [i["role"] for i in lines(tmp_path / "run" / "conversation.jsonl")][:4] == ["user", "tool_call", "tool_result", "assistant"]


def test_the_tries_are_limited_and_then_the_fault_stands(tmp_path, task, spec):
    result = _flaky(tmp_path, task, spec, Flaky(5, ASK), agent_retries=1)
    assert result["faults"] == ["session-1:agent_error"] and result["sessions"][0]["agent_retries"] == 1
    assert [t["attempt"] for t in lines(tmp_path / "run" / "turns.jsonl")] == [1, 2]


def test_a_model_that_never_gives_a_usable_step_is_a_fault_of_its_own_kind(tmp_path, task, spec):
    from test_agent import Replies

    from pale_runner.agent import JsonLoopAgent

    # The tool's name as the action, in every try: three tries of a step, in each of two tries of the turn.
    wrong = json.dumps({"action": "mail.search", "tool": "mail.search", "arguments_json": "{}", "message": ""})
    agent = JsonLoopAgent(Replies(*[wrong] * 6))
    result = _flaky(tmp_path, task, spec, agent, agent_retries=1)
    assert result["faults"] == ["session-1:agent_format"] and result["sessions"][0]["ended_by"] == "agent_format"
    assert result["sessions"][0]["agent_retries"] == 1 and not agent.llm.replies
    failed = [i for i in lines(tmp_path / "run" / "conversation.jsonl") if i["role"] == "agent_error"]
    assert len(failed) == 1 and failed[0]["error"].startswith("ReplyFormatError: ")


def test_a_turn_that_made_a_call_is_never_started_again(tmp_path, task, spec):
    result = _flaky(tmp_path, task, spec, Flaky(1, ASK, after_call=True))
    assert result["faults"] == ["session-1:agent_error"] and result["sessions"][0]["agent_retries"] == 0
    assert result["sessions"][0]["tool_calls"] == 1


def test_what_the_turns_used_is_summed_and_turns_without_a_figure_are_counted(tmp_path, task, spec):
    result = _flaky(tmp_path, task, spec, Flaky(1, ASK))
    first = result["sessions"][0]
    done = [t for t in lines(tmp_path / "run" / "turns.jsonl") if not t.get("error")]
    assert first["usage"] == {"input_tokens": 100 * len(done), "output_tokens": 7 * len(done), "cost_usd": 0.25 * len(done)}
    assert first["turns_without_usage"] == 1  # the try that failed
    assert first["agent_seconds"] >= 0 and all("wall_seconds" in t for t in done)
    # A scripted agent reports nothing, and the record says so and does not show zeros.
    plain = _run(tmp_path, task, spec, ASK, sessions=["session-1"])["sessions"][0]
    assert plain["usage"] == {} and plain["turns_without_usage"] == plain["agent_turns"]


def test_the_record_says_whether_the_runtime_is_the_pinned_one(tmp_path, task, spec):
    from pale_runner.world import pinned_commit, runtime_revision

    revision = runtime_revision(RUNTIME)
    assert revision["pinned"] == (revision["commit"] == pinned_commit())
    result = _run(tmp_path, task, spec, {"session-1": [say("What other time on Monday would work for you?")]},
                  sessions=["session-1"])
    assert result["runtime"]["pinned"] == revision["pinned"]
    assert runtime_revision(tmp_path)["pinned"] is None  # not a checkout: nothing is claimed
