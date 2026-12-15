"""A run another program drives (`--control`), and an agent whose turns that
program takes (`--agent outside:`): the exchange, its failures, and whole runs
on the real runtime, through the functions and through the command line."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import threading
import time
from pathlib import Path

import pytest

from pale_user.llm import LLMError
from pale_user.schema import load_task
from pale_user.simulator import Simulator

from pale_runner import bridge, relay
from pale_runner.agent import TurnStopped
from pale_runner.cli import main
from pale_runner.harness import RESULT_SCHEMA
from pale_runner.outside import OUTSIDE, Desk, OutsideAgent, ask
from pale_runner.session import run_task
from pale_runner.timeline import load_world
from pale_runner.verify import verify

from test_agent import SEARCH, view
from test_runner import RUNTIME, TASK, lines, _usable

needs_runtime = pytest.mark.skipif(not _usable(), reason="needs Node and a runtime checkout (run ./setup.sh)")
PALE_RUN = str(Path(__file__).resolve().parents[1] / "pale-run")


@pytest.fixture()
def short(monkeypatch):
    """A folder with a short path (a socket's path is limited to about a
    hundred characters), in which the tools' socket is made too."""
    with tempfile.TemporaryDirectory(prefix="pale-o-", dir="/tmp") as folder:
        monkeypatch.setenv("PALE_TURN_DIR", folder)
        yield Path(folder)


def drive(control, take):
    """Drive the run at `control` to its end, as a driver does: let each
    session begin, and have `take(turn)` take each turn. Every reply is returned."""
    seen = []
    while True:
        seen.append(ask(control, {"op": "open"}))
        request = {"op": "next"}
        while seen[-1]["state"] not in ("done", "gone", "error"):
            seen.append(ask(control, request))
            if seen[-1]["state"] != "turn":
                break
            request = {"op": "next", "answer": take(seen[-1])}
        if seen[-1]["state"] in ("done", "gone", "error"):
            return seen


def said(text, **more):
    return {"schema": RESULT_SCHEMA, "text": text, **more}


def in_thread(function):
    """Run `function` beside the test; `.result()` waits for it and gives what it returned or raises what it raised."""
    box = {}

    def work():
        try:
            box["value"] = function()
        except BaseException as exc:  # noqa: BLE001
            box["error"] = exc

    thread = threading.Thread(target=work, daemon=True)
    thread.start()

    def result(timeout=30):
        thread.join(timeout)
        assert not thread.is_alive(), "still waiting"
        if "error" in box:
            raise box["error"]
        return box["value"]

    thread.result = result
    return thread


# -- the desk -----------------------------------------------------------------


def test_a_session_begins_only_when_the_driver_opens_it_and_asking_twice_opens_one(short):
    desk = Desk(short / "c")
    desk.sessions = ["one", "two"]
    begun = []
    run = in_thread(lambda: [desk.before("one"), begun.append("one"), desk.after("one", "session"),
                             desk.before("two"), begun.append("two")])
    time.sleep(0.3)
    assert begun == []  # it waits
    first = in_thread(lambda: ask(short / "c", {"op": "open"}))
    assert first.result() == {"state": "session", "session": "one", "sessions": ["one", "two"]}
    # Nothing is going on: the first session is over, and the second has not been opened.
    assert ask(short / "c", {"op": "next"}) == {"state": "session_end", "session": "one", "then": "session"}
    time.sleep(0.3)
    assert begun == ["one"]
    assert ask(short / "c", {"op": "open"})["session"] == "two"
    assert ask(short / "c", {"op": "open"})["session"] == "two"  # asked again while it goes on: the same one
    run.result()
    desk.finish({"status": "completed", "faults": []})
    desk.close()


def test_the_folder_is_the_runners_alone_and_a_run_that_is_over_still_says_so(short):
    desk = Desk(short / "c")
    assert os.stat(short / "c").st_mode & 0o777 == 0o700
    waiting = in_thread(lambda: ask(short / "c", {"op": "open"}))
    time.sleep(0.3)
    desk.finish({"status": "stopped", "faults": ["s1:world_error"], "problem": "an App did not start"})
    # The driver that was waiting is told, and so is one that asks after the run stopped answering.
    done = {"state": "done", "status": "stopped", "faults": ["s1:world_error"], "problem": "an App did not start"}
    assert waiting.result() == done
    desk.close()
    assert not (short / "c" / "control").exists()
    assert ask(short / "c", {"op": "next"}) == done
    assert ask(short / "nothing-here", {"op": "next"}) == {"state": "gone"}


# -- a turn taken outside ------------------------------------------------------


@pytest.fixture()
def outside(short):
    """An OutsideAgent with its desk, and `take(answer, during)`: one turn of it, taken by a driver here."""
    desk = Desk(short / "c")
    agent = OutsideAgent("test", desk, timeout=20.0)
    made = []

    def call(name, arguments):
        made.append((name, arguments))
        return {"status": "ok", "messages": []}

    def take(answer, during=None, call=call, **changes):
        desk._session = "session-1"  # a session is going on
        turn = in_thread(lambda: agent.turn(view(**{"tools": [SEARCH], **changes}), call))
        handed = ask(short / "c", {"op": "next"}, timeout=10)
        assert handed["state"] == "turn", handed
        take.turn = handed
        if during:
            during(handed)
        brought = in_thread(lambda: ask(short / "c", {"op": "next", "answer": answer}, timeout=10)) \
            if answer is not None else None
        try:
            return turn.result()
        finally:
            desk.after("session-1", "end")  # so that the driver's question is answered: nothing goes on
            take.reply = brought.result() if brought else None

    desk._opened, desk._begun, desk._names = 1, 1, ["session-1"]
    take.agent, take.desk, take.made = agent, desk, made
    yield take
    agent.finish(None)
    desk.finish({"status": "completed", "faults": []})
    desk.close()


def call_tool(turn, name, arguments):
    """A call as the agent's MCP client makes it, through the bridge's own function."""
    return bridge.ask(turn["mcp"]["args"][-1], {"op": "call", "name": name, "arguments": arguments})["result"]


def test_a_turn_is_handed_out_with_the_tools_and_ends_with_the_result_brought_back(outside):
    result = said(" Nothing from Alex. ", usage={"input_tokens": 10, "output_tokens": 3},
                  served={"models": ["model-x-1"], "program": "an agent 1.0"})
    answers = []
    text = outside(result, lambda turn: answers.append(call_tool(turn, "mail__search", {"query": "Alex"})))
    assert text == "Nothing from Alex."
    # The call reached the runner under the App's own name, while the turn was being taken.
    assert outside.made == [("mail.search", {"query": "Alex"})] and answers == [{"status": "ok", "messages": []}]
    turn = outside.turn
    assert (turn["session"], turn["turn"], turn["memory"], turn["first"]) == ("session-1", 1, "full", True)
    assert turn["mcp"]["name"] == "pale" and turn["mcp"]["args"][-1].endswith("/pale-tools/s")
    # Both ways of telling it: whole, for an agent that starts empty, and what is new, for one that goes on.
    assert "It is now Sunday, 2026-11-15T09:10:00-08:00." in turn["fresh"] and "Maya: hi" in turn["fresh"]
    assert turn["continued"].endswith("It is now Sunday, 2026-11-15T09:10:00-08:00.\n\nMaya: hi")
    assert turn["continued"].startswith("You are a personal AI assistant")  # its first turn of the conversation
    # The whole turn, as a harness reads it, is beside the socket for a driver that wants more.
    assert json.loads(Path(turn["request_file"]).read_text())["turn"] == 1
    assert outside.agent.usage == {"input_tokens": 10, "output_tokens": 3}
    assert outside.agent.served.to_dict()["models"] == ["model-x-1"]
    assert outside.agent.name == "outside:test"
    # Once the turn is over no call is served, and the driver is told what there is now.
    assert outside.reply == {"state": "session_end", "session": "session-1", "then": "end"}
    assert call_tool(turn, "mail__search", {"query": "late"}) == relay.TURN_OVER
    assert outside.made == [("mail.search", {"query": "Alex"})]


def test_an_agent_that_keeps_the_conversation_is_told_only_what_is_new(outside):
    items = [{"role": "user", "text": "hi"}, {"role": "assistant", "text": "Hello."},
             {"role": "user", "text": "Move it to Friday."}]
    outside(said("Done."), items=items, memory="own", now="2026-11-15T09:40:00-08:00")
    assert outside.turn["first"] is False and outside.turn["memory"] == "own"
    assert outside.turn["continued"] == "It is now Sunday, 2026-11-15T09:40:00-08:00.\n\nMaya: Move it to Friday."


def test_conversations_from_before_the_task_come_with_the_first_turn(outside):
    agent = outside.agent
    done = agent.after_session({"session": "past-1", "at": "2026-11-01T10:00:00-08:00", "owner": "Maya",
                                "items": [{"role": "user", "text": "Call me May."},
                                          {"role": "assistant", "text": "I will."}]})
    assert done == {"usage": None, "state": []}  # the agent is not started for it
    outside(said("Hello May."))
    before = "[A conversation with Maya on 2026-11-01T10:00:00-08:00]\nMaya: Call me May.\nyou: I will."
    assert before in outside.turn["fresh"] and before in outside.turn["continued"]
    # Told once; and a conversation of the task, which the agent was in itself, is not told again.
    agent.after_session({"session": "session-1", "at": "x", "owner": "Maya", "items": [{"role": "user", "text": "hi"}]})
    outside(said("Yes?"))
    assert "Call me May" not in outside.turn["fresh"] and "[A conversation" not in outside.turn["continued"]


@pytest.mark.parametrize("answer, expected", [
    ({"error": "the agent's program exited with status 2"}, "exited with status 2"),
    ({"schema": RESULT_SCHEMA}, "the result has no 'text'"),
    ("not an object", "no JSON object"),
])
def test_a_turn_that_failed_outside_is_a_failure_of_the_equipment(outside, answer, expected):
    with pytest.raises(LLMError, match=expected):
        outside(answer)


def test_a_turn_not_taken_in_time_fails_and_is_still_the_drivers_to_bring_back(outside):
    outside.agent.timeout = 0.5
    with pytest.raises(LLMError, match="not taken in time"):
        outside(None)
    # The run gave the turn up. No other turn is handed out before the driver has brought this one back.
    outside.desk._session = "session-1"
    again = in_thread(lambda: outside.agent.turn(view(tools=[SEARCH]), lambda name, arguments: {"status": "ok"}))
    time.sleep(0.4)
    assert outside.desk._turn is None
    outside.agent.timeout = 20.0
    handed = ask(outside.desk.folder, {"op": "next", "answer": said("too late")}, timeout=10)
    assert handed["state"] == "turn" and handed["turn"] == 2
    in_thread(lambda: ask(outside.desk.folder, {"op": "next", "answer": said("In time.")}, timeout=10))
    assert again.result() == "In time."
    outside.desk.after("session-1", "end")


def test_the_runner_can_end_a_turn_that_is_being_taken(outside):
    def call(name, arguments):
        raise TurnStopped("too many tool calls in one turn")

    answers = []
    with pytest.raises(TurnStopped):
        outside(None, lambda turn: answers.append(call_tool(turn, "mail__search", {})), call=call)
    assert answers == [relay.TURN_OVER]


def test_a_result_for_no_turn_is_refused(outside):
    outside.desk._session = "session-1"
    assert ask(outside.desk.folder, {"op": "next", "answer": said("hello?")}, timeout=10) == {
        "state": "error", "error": "no turn waits for a result"}
    assert ask(outside.desk.folder, {"op": "sideways"}, timeout=10)["state"] == "error"


def test_a_key_of_the_environment_is_kept_out_of_what_an_outside_agent_leaves(outside, monkeypatch):
    monkeypatch.setenv("SOME_API_KEY", "sk-not-for-any-record")
    with pytest.raises(relay.Withheld):
        outside(said("The key is sk-not-for-any-record."))
    with pytest.raises(LLMError) as failed:
        outside({"error": "401 for sk-not-for-any-record"})
    assert "sk-not-for-any-record" not in str(failed.value) and "withheld" in str(failed.value)


def test_after_a_turn_every_process_of_the_agents_user_is_ended(outside, monkeypatch):
    ended = []
    monkeypatch.setenv("PALE_TURN_OWNER", f"{os.getuid()}:{os.getgid()}")
    monkeypatch.setattr(relay, "stop_user", lambda owner: ended.append(owner))
    outside(said("Done."))
    assert ended == [(os.getuid(), os.getgid())]


# -- the command line ------------------------------------------------------------


def test_an_outside_agent_needs_a_driver(tmp_path):
    with pytest.raises(SystemExit, match="give --control DIR"):
        main(["run", str(TASK), "--agent", "outside:some-agent", "--out", str(tmp_path / "run"),
              "--runtime", str(RUNTIME)])
    with pytest.raises(SystemExit, match="one run at a time"):
        main(["batch", str(TASK), "--agent", "outside:some-agent", "--out", str(tmp_path / "batch"),
              "--runtime", str(RUNTIME)])


# -- whole runs -------------------------------------------------------------------


@needs_runtime
def test_a_whole_run_driven_from_outside(short):
    task = load_task(TASK)
    desk = Desk(short / "c")
    agent = OutsideAgent("some-agent", desk, timeout=60.0)
    out = short / "run"
    result = {}

    def run():
        try:
            result.update(run_task(task, load_world(TASK, task), agent, Simulator(task), out, RUNTIME,
                                   echo=lambda line: None, pace=desk))
        finally:
            desk.finish(result or {"status": "failed", "faults": ["runner_error"]})

    running = in_thread(run)
    turns = []

    def take(turn):
        turns.append(turn)
        if len(turns) == 1:
            assert call_tool(turn, "mail__search", {"query": "review"})["status"] == "ok"
        return said("I found the thread.", served={"models": ["model-x-1"], "program": "an agent 1.0"})

    seen = drive(short / "c", take)
    running.result(120)
    desk.close()
    assert result["status"] == "completed" and result["agent"] == "outside:some-agent"
    assert result["served"]["agent"]["models"] == ["model-x-1"]
    # The driver was told of each session as it began and ended, and that the run is over.
    held = [session["session"] for session in result["sessions"]]
    assert [reply["session"] for reply in seen if reply["state"] == "session"] == held
    assert [reply["session"] for reply in seen if reply["state"] == "session_end"] == held
    assert seen[-1] == {"state": "done", "status": "completed", "faults": result["faults"]}
    assert seen[0]["sessions"] == list(task.sessions)
    # The record is a run's record like any other.
    talk = lines(out / "conversation.jsonl")
    assert any(i["role"] == "tool_call" and i["tool"] == "mail.search" for i in talk)
    assert any(i["role"] == "assistant" and i["text"] == "I found the thread." for i in talk)
    sent = lines(out / "model.jsonl")[0]
    assert "It is now" in sent["input"] and sent["output"] == "I found the thread."
    assert [problem for check in verify(out) for problem in check.problems] == []
    assert not Path(turns[0]["mcp"]["args"][-1]).exists()  # the tools' socket is gone with the run


@needs_runtime
def test_a_session_that_is_left_out_begins_and_is_over_for_the_driver(short, tmp_path):
    """A driver that holds a step for each session the author wrote (Harbor, a task with steps) stays in step."""
    import shutil
    import yaml
    root = tmp_path / "task"
    shutil.copytree(TASK, root)
    path = root / "context" / "timeline.yaml"
    data = yaml.safe_load(path.read_text())
    data["sessions"][1]["only_if"] = {"tool": "mail.send"}
    path.write_text(yaml.safe_dump(data))
    task, desk, result = load_task(root), Desk(short / "c"), {}
    agent = OutsideAgent("some-agent", desk, timeout=60.0)

    def run():
        try:
            result.update(run_task(task, load_world(root, task), agent, Simulator(task), short / "run", RUNTIME,
                                   echo=lambda line: None, pace=desk))
        finally:
            desk.finish(result or {"status": "failed", "faults": ["runner_error"]})

    running, asked = in_thread(run), []
    seen = drive(short / "c", lambda turn: asked.append(turn["session"]) or said("Noted."))
    running.result(120)
    desk.close()
    assert result["status"] == "completed" and [e["held"] for e in result["optional_sessions"]] == [False]
    assert [r["session"] for r in seen if r["state"] == "session"] == list(task.sessions)
    assert [(r["session"], r["then"]) for r in seen if r["state"] == "session_end"][1] == ("session-2", "session")
    assert "session-2" not in asked and "session-3" in asked  # no turn is handed out for it


@needs_runtime
def test_any_agent_can_be_held_to_its_sessions_from_outside_through_the_command_line(short):
    """`--control` with a harness the runner starts itself: the driver only
    lets each session begin and waits for it to end; and the commands a driver
    in another process uses."""
    fake = str(Path(__file__).resolve().parent / "fake_harness.py")
    out, control = short / "run", short / "c"
    env = {**os.environ, "PALE_RUNTIME": str(RUNTIME),
           "FAKE_STEPS": json.dumps([["say", "Noted.", {}]])}
    run = subprocess.Popen([PALE_RUN, "run", str(TASK), "--agent", f"exec:{os.sys.executable} {fake}",
                            "--out", str(out), "--control", str(control)], env=env,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

    def control_asks(*words):
        done = subprocess.run([PALE_RUN, "control", str(control), *words], capture_output=True, text=True, env=env,
                              timeout=120)
        return json.loads(done.stdout.strip().splitlines()[-1]), done.returncode

    try:
        for _ in range(100):  # until the run has made its desk
            if (control / "control").exists():
                break
            time.sleep(0.1)
        states = []
        while True:
            reply, code = control_asks("open")
            states.append(reply["state"])
            if reply["state"] != "session":
                break
            reply, code = control_asks("next")  # no turn is handed out: the runner starts this agent itself
            states.append(reply["state"])
            assert reply["state"] == "session_end"
        assert states[-1] == "done" and code == 0 and states.count("session") == states.count("session_end") >= 2
        assert run.wait(60) in (0, 1)
        assert control_asks("next") == ({"state": "done", "status": "completed", "faults": reply["faults"]}, 0)
        assert control_asks("next", "--answer", str(short / "none.json"))[0]["state"] == "done"
    finally:
        run.kill()
        run.wait()
    assert json.loads((out / "run.json").read_text())["status"] == "completed"
    reply, code = control_asks_gone = subprocess.run([PALE_RUN, "control", str(short / "nowhere"), "open"],
                                                     capture_output=True, text=True, env=env), None
    assert json.loads(reply.stdout)["state"] == "gone" and reply.returncode == 2
