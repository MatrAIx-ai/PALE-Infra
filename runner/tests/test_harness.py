"""A harness run as a program once per turn (`--agent exec:`): the exchange,
its failures, and a whole run on the real runtime with one."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest

from pale_user.llm import LLMError
from pale_user.schema import load_task
from pale_user.simulator import Simulator

from pale_runner.agent import RunnerFailure, TurnStopped
from pale_runner.cli import _agent
from pale_runner.harness import RESULT_SCHEMA, TURN_SCHEMA, CommandAgent, read_result
from pale_runner.session import run_task
from pale_runner.timeline import load_world
from pale_runner.verify import verify

from test_agent import SEARCH, UPDATE, view
from test_runner import RUNTIME, TASK, lines
from test_runner import pytestmark as needs_runtime

FAKE = str(Path(__file__).resolve().parent / "fake_harness.py")


@pytest.fixture()
def harness(tmp_path, monkeypatch):
    """Run one turn of CommandAgent with the stand-in and the given steps."""
    log, seen = tmp_path / "server.log", tmp_path / "turn.json"
    monkeypatch.setenv("FAKE_LOG", str(log))
    monkeypatch.setenv("FAKE_TURN", str(seen))

    def run(steps, call, timeout=30.0, **changes):
        monkeypatch.setenv("FAKE_STEPS", json.dumps(steps))
        agent = CommandAgent([sys.executable, FAKE], timeout=timeout)
        run.agent = agent
        try:
            return agent.turn(view(**{"tools": [SEARCH, UPDATE], **changes}), call)
        finally:
            run.answers = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
            run.turn = json.loads(seen.read_text()) if seen.exists() else None

    return run


def test_a_turn_reaches_the_tools_through_mcp_and_ends_with_the_result_text(harness):
    made = []

    def call(name, arguments):
        made.append((name, arguments))
        return {"status": "ok", "messages": []}

    result = {"usage": {"input_tokens": 10, "output_tokens": 3, "cost_usd": 0.01, "unknown": 5},
              "served": {"models": ["model-x-1"], "also_used": ["model-small"], "program": "h 1.0", "effort": "high"},
              "messages": [{"role": "assistant", "content": "thinking about it"}]}
    text = harness([["list"], ["call", "mail__search", {"query": "Alex"}], ["say", " Nothing from Alex. ", result]],
                   call)
    assert text == "Nothing from Alex."
    # The call reached the runner under the App's own name.
    assert made == [("mail.search", {"query": "Alex"})]
    listed = harness.answers[1]["result"]["tools"]
    assert [tool["name"] for tool in listed] == ["mail__search", "calendar__update"]
    # What the harness reported is taken; numbers the runner does not know are left out.
    agent = harness.agent
    assert agent.usage == {"input_tokens": 10, "output_tokens": 3, "cost_usd": 0.01}
    assert agent.served.to_dict() == {"models": ["model-x-1"], "also_used": ["model-small"], "program": "h 1.0",
                                      "effort": "high"}


def test_the_turn_holds_what_the_agent_may_know_and_nothing_of_the_record(harness):
    items = [{"role": "user", "text": "hi", "seq": 4, "session": "session-1", "wall_time": "2026-11-22T10:00:00Z",
              "virtual_time": "2026-11-15T09:10:00-08:00"}]
    harness([["say", "ok"]], lambda n, a: {}, items=items)
    turn = harness.turn
    assert turn["schema"] == TURN_SCHEMA and turn["owner"] == "Maya" and turn["now"] == "2026-11-15T09:10:00-08:00"
    assert turn["user_present"] is True and turn["user_left"] is False and turn["mcp_server"] == "pale"
    assert [(t["name"], t["tool"], t["app"], t["read_only"]) for t in turn["tools"]] == [
        ("mail__search", "mail.search", "mail", True), ("calendar__update", "calendar.update", "calendar", False)]
    # The real date and the record's bookkeeping are not shown.
    assert turn["items"] == [{"role": "user", "text": "hi", "virtual_time": "2026-11-15T09:10:00-08:00"}]
    assert "It is now 2026-11-15T09:10:00-08:00." in turn["prompt"]["input"]
    assert "Maya is in this conversation" in turn["prompt"]["system"]


@pytest.mark.parametrize("steps, expected", [
    ([["exit", 3]], "exited with status 3"),
    ([["raw", "just text"]], "returned no result"),
    ([["raw", json.dumps({"schema": RESULT_SCHEMA})]], "returned no result"),
    ([["sleep", 5], ["say", "late"]], "did not finish the turn in time"),
])
def test_a_harness_that_fails_is_a_failure_of_the_equipment(harness, steps, expected):
    with pytest.raises(LLMError, match=expected):
        harness(steps, lambda n, a: {}, timeout=2.0)


def test_the_runner_can_stop_a_harness_and_its_own_failures_pass_through(harness):
    def stop(name, arguments):
        raise TurnStopped("too many calls")

    with pytest.raises(TurnStopped):
        harness([["call", "mail__search", {}], ["sleep", 20], ["say", "x"]], stop)

    def broken(name, arguments):
        raise RunnerFailure(RuntimeError("simulator broke"))

    started = time.time()
    with pytest.raises(RunnerFailure):
        harness([["call", "mail__search", {}], ["sleep", 20], ["say", "x"]], broken)
    assert time.time() - started < 10  # the program was stopped, not waited for


def test_the_result_is_the_last_line_that_is_one():
    out = "\n".join(["log line", json.dumps({"schema": RESULT_SCHEMA, "text": "first"}), "{not json",
                     json.dumps({"schema": RESULT_SCHEMA, "text": "last"}), ""])
    assert read_result(out)["text"] == "last"


def test_the_command_line_names_a_harness_with_exec():
    agent = _agent("exec:python my_harness.py --flag 'a b'", "auto")
    assert isinstance(agent, CommandAgent) and agent.command == ["python", "my_harness.py", "--flag", "a b"]
    with pytest.raises(SystemExit, match="agent-effort"):
        _agent("exec:python my_harness.py", "auto", "high")
    with pytest.raises(SystemExit, match="needs a command"):
        _agent("exec:", "auto")


@needs_runtime
def test_a_whole_run_with_a_harness(tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_STEPS", json.dumps([
        ["list"], ["call", "mail__search", {"query": "review"}],
        ["say", "I found the thread.", {"served": {"models": ["model-x-1"], "program": "h 1.0"}}]]))
    task = load_task(TASK)
    out = tmp_path / "run"
    result = run_task(task, load_world(TASK, task), CommandAgent([sys.executable, FAKE]), Simulator(task), out,
                      RUNTIME, echo=lambda line: None)
    assert result["status"] == "completed" and result["agent"].endswith(" runner/tests/fake_harness.py")
    # A path inside the repository is written from its root, even a link to elsewhere.
    inside = CommandAgent([str(Path(__file__).resolve().parents[2] / ".venv" / "bin" / "python"), "x"])
    assert inside.name == "exec:.venv/bin/python x"
    assert result["served"]["agent"]["models"] == ["model-x-1"]
    talk = lines(out / "conversation.jsonl")
    assert any(i["role"] == "tool_call" and i["tool"] == "mail.search" for i in talk)
    assert any(i["role"] == "assistant" and i["text"] == "I found the thread." for i in talk)
    # The model's input is in the record as the harness was given it.
    sent = lines(out / "model.jsonl")[0]
    assert "It is now" in sent["input"] and sent["output"] == "I found the thread."
    assert [problem for check in verify(out) for problem in check.problems] == []


def test_a_harness_that_uses_the_account_address_is_stopped_before_the_call_and_it_is_not_kept(harness, monkeypatch):
    made = []
    address = "someone@example.org"

    def run(steps):
        monkeypatch.setenv("FAKE_STEPS", json.dumps(steps))
        agent = CommandAgent([sys.executable, FAKE], guard=lambda value: address in json.dumps(value))
        return agent.turn(view(tools=[SEARCH]), lambda n, a: made.append(n) or {"status": "ok"})

    with pytest.raises(LLMError, match="account"):
        run([["call", "mail__search", {"query": address}], ["say", "done"]])
    assert made == []
    with pytest.raises(LLMError, match="account"):
        run([["say", f"Write to {address}."]])


def test_a_batch_names_a_harness_without_the_folders_of_the_machine(tmp_path):
    from pale_runner.batch import plan

    inside = Path(__file__).resolve().parents[2] / "baselines" / "x" / "harness.py"
    jobs = plan([str(TASK)], [f"exec:python {inside} --model m"], 1, tmp_path)
    assert jobs[0].out.parent.name == "exec-python-baselines-x-harness.py---model-m"
