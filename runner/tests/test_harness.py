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


def test_a_harness_in_a_container_of_its_own_names_its_bridge_and_the_turns_folder(harness, monkeypatch):
    # As in a container: the bridge started as a plain script by the command
    # given, the turn's folder made where it is mounted.
    import shutil
    import tempfile
    bridge = Path(__file__).resolve().parents[1] / "src" / "pale_runner" / "bridge.py"
    mounted = tempfile.mkdtemp(prefix="pale-turns-", dir="/tmp")  # short: a socket's path is limited
    try:
        monkeypatch.setenv("PALE_BRIDGE_COMMAND", f"{sys.executable} {bridge}")
        monkeypatch.setenv("PALE_TURN_DIR", mounted)
        monkeypatch.setenv("PYTHONPATH", "")  # the bridge needs nothing of this checkout
        found = Path(mounted) / "server.json"
        monkeypatch.setenv("FAKE_SERVER", str(found))
        made = []
        text = harness([["list"], ["call", "mail__search", {}], ["say", "Done."]],
                       lambda name, arguments: made.append(name) or {"status": "ok"})
        assert text == "Done." and made == ["mail.search"]
        seen = json.loads(found.read_text())
        assert seen["config"].startswith(mounted + "/pale-agent-")
        assert seen["server"] == {"command": sys.executable, "args": [str(bridge), seen["config"][:-len("mcp.json")] + "s"]}
        assert not Path(seen["config"]).exists()  # the turn's folder is gone once the turn is over
        monkeypatch.setenv("PALE_TURN_DIR", "/nonexistent/folder")
        with pytest.raises(RunnerFailure, match="PALE_TURN_DIR"):  # the runner's setup, not the agent
            harness([["say", "x"]], lambda name, arguments: {})
    finally:
        shutil.rmtree(mounted, ignore_errors=True)


def test_a_harness_run_as_another_user_is_given_its_turns_files(harness, tmp_path, monkeypatch):
    # As in a Harbor environment, where the harness runs as a user who cannot
    # read the task. Here that user is this one: changing to another needs root.
    import os
    found = tmp_path / "server.json"
    monkeypatch.setenv("FAKE_SERVER", str(found))
    monkeypatch.setenv("PALE_TURN_OWNER", f"{os.getuid()}:{os.getgid()}")
    assert harness([["list"], ["say", "Done."]], lambda name, arguments: {}) == "Done."
    seen = json.loads(found.read_text())
    # The folder can be entered, not listed; the working directory is the program's.
    assert seen["folder_mode"] == 0o711 and seen["cwd_owner"] == os.getuid()
    monkeypatch.setenv("PALE_TURN_OWNER", "pale-agent")
    with pytest.raises(RunnerFailure, match="PALE_TURN_OWNER"):  # the runner's setup, not the agent
        harness([["say", "x"]], lambda name, arguments: {})


def test_after_a_turn_every_process_of_the_harnesss_user_is_ended(monkeypatch):
    # Only a runner that is root does it, and only for another user: kill(-1) run as that user.
    import os
    from pale_runner import relay
    ran = []
    monkeypatch.setattr(relay.subprocess, "run", lambda argv, **options: ran.append((argv, options)))
    relay.stop_user((os.getuid(), os.getgid()))  # not root: nothing
    assert ran == []
    monkeypatch.setattr(relay.os, "geteuid", lambda: 0)
    relay.stop_user((0, 0))  # root itself: never
    relay.stop_user((1500, 1500))
    (argv, options), = ran
    assert "os.kill(-1, signal.SIGKILL)" in argv[-1]
    assert (options["user"], options["group"], options["extra_groups"]) == (1500, 1500, [])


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
    assert "It is now Sunday, 2026-11-15T09:10:00-08:00." in turn["prompt"]["input"]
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


@needs_runtime
def test_a_harness_reaches_the_search_memorys_tools_through_mcp_like_any_other(tmp_path, monkeypatch):
    from pale_runner.session import RunOptions

    root = Path(__file__).resolve().parents[2] / "tasks" / "shed"
    task = load_task(root)
    (past,) = task.past
    word = past.messages[0][1].split()[0]
    log = tmp_path / "server.log"
    monkeypatch.setenv("FAKE_LOG", str(log))
    monkeypatch.setenv("FAKE_STEPS", json.dumps([
        ["list"], ["call", "search_conversations", {"query": word, "limit": 1}],
        ["call", "read_conversation", {"id": past.id}], ["say", "I looked it up."]]))
    out = tmp_path / "run"
    result = run_task(task, load_world(root, task), CommandAgent([sys.executable, FAKE]), Simulator(task), out,
                      RUNTIME, options=RunOptions(memory="search", sessions=[list(task.sessions)[0]]),
                      echo=lambda line: None)
    assert result["faults"] == []
    answers = [json.loads(line) for line in log.read_text().splitlines()]
    listed = next(answer["result"]["tools"] for answer in answers if "tools" in (answer.get("result") or {}))
    assert {"search_conversations", "read_conversation"} <= {tool["name"] for tool in listed}
    talk = lines(out / "conversation.jsonl")
    found = [i["result"] for i in talk if i["role"] == "tool_result" and i["tool"] == "search_conversations"]
    assert found[0]["status"] == "ok" and found[0]["matches"][0]["conversation"] == past.id
    read = [i["result"] for i in talk if i["role"] == "tool_result" and i["tool"] == "read_conversation"]
    assert len(read[0]["messages"]) == len(past.messages)
    assert result["served"]["memory"]["lookups"]["searches"] >= 1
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


# -- found in review: paths, process groups, line separators, what reaches the record -----------------


def test_a_relative_path_in_the_command_is_taken_from_where_the_runner_was_started(harness, monkeypatch):
    monkeypatch.chdir(Path(FAKE).parent)
    monkeypatch.setenv("FAKE_STEPS", json.dumps([["say", "done"]]))
    agent = CommandAgent([sys.executable, Path(FAKE).name])  # run in an empty folder of its own
    assert agent.turn(view(tools=[SEARCH]), lambda n, a: {"status": "ok"}) == "done"
    assert agent.name.endswith(" runner/tests/fake_harness.py")
    # The batch's name for it is the agent's.
    from pale_runner.harness import shown_spec

    assert shown_spec(f"exec:{sys.executable} fake_harness.py") == agent.name


def test_a_harness_out_of_time_is_stopped_with_every_process_it_started(harness, monkeypatch):
    # A wrapper that does not hand its process over: its child holds the output open.
    monkeypatch.setenv("FAKE_STEPS", json.dumps([["sleep", 30], ["say", "late"]]))
    agent = CommandAgent(["/bin/sh", "-c", '"$0" "$1"; true', sys.executable, FAKE], timeout=2)
    started = time.monotonic()
    with pytest.raises(LLMError, match="in time"):
        agent.turn(view(tools=[SEARCH]), lambda n, a: {"status": "ok"})
    assert time.monotonic() - started < 10


def test_a_result_holding_a_line_separator_is_read_whole():
    text = "Line one line two\x85end"
    out = "log\n" + json.dumps({"schema": RESULT_SCHEMA, "text": text}, ensure_ascii=False) + "\n"
    assert read_result(out)["text"] == text
    from pale_user.claude_code import read_output

    reply, _ = read_output(json.dumps({"type": "result", "subtype": "success", "result": text},
                                      ensure_ascii=False) + "\n")
    assert reply["result"] == text


def test_output_that_is_not_utf8_is_a_failure_of_the_equipment():
    agent = CommandAgent(["/bin/sh", "-c", "printf '\\377\\376' >&2; exit 1"])
    with pytest.raises(LLMError, match="status 1"):
        agent.turn(view(tools=[SEARCH]), lambda n, a: {"status": "ok"})


def test_what_holds_the_account_address_is_withheld_from_errors_and_never_retried(tmp_path, monkeypatch):
    from pale_runner.relay import Withheld

    address = "someone@example.org"
    guard = lambda value: address in json.dumps(value)  # noqa: E731
    monkeypatch.setenv("FAKE_STEPS", json.dumps([["raw", f"log: writing to {address}"]]))
    with pytest.raises(LLMError) as caught:
        CommandAgent([sys.executable, FAKE], guard=guard).turn(view(tools=[SEARCH]), lambda n, a: {"status": "ok"})
    assert address not in str(caught.value) and "withheld" in str(caught.value)
    monkeypatch.setenv("FAKE_STEPS", json.dumps([["say", f"Write to {address}."]]))
    with pytest.raises(Withheld):
        CommandAgent([sys.executable, FAKE], guard=guard).turn(view(tools=[SEARCH]), lambda n, a: {"status": "ok"})


def test_reported_model_names_are_names_whatever_their_form(harness):
    harness([["say", "done", {"served": {"models": "model-x-1", "also_used": "small"}}]],
            lambda n, a: {"status": "ok"})
    assert harness.agent.served.to_dict()["models"] == ["model-x-1"]
    assert harness.agent.served.to_dict()["also_used"] == ["small"]


def test_a_path_is_shown_without_the_folders_of_the_machine():
    from pale_runner.harness import HOME, REPOSITORY, _shown

    assert _shown(f"--config={REPOSITORY}/baselines/x.json") == "--config=baselines/x.json"
    assert _shown(str(HOME / "elsewhere" / "h.py")) == "~/elsewhere/h.py"
    assert _shown("/opt/tool") == "/opt/tool"
    assert CommandAgent(["python", "--flag", "a b"]).name == "exec:python --flag 'a b'"


@needs_runtime
def test_a_turn_that_holds_the_account_address_is_a_fault_not_tried_again(tmp_path, monkeypatch):
    address = "someone@example.org"
    monkeypatch.setenv("FAKE_STEPS", json.dumps([["say", f"I wrote to {address}."]]))
    task = load_task(TASK)
    agent = CommandAgent([sys.executable, FAKE], guard=lambda value: address in json.dumps(value))
    result = run_task(task, load_world(TASK, task), agent, Simulator(task), tmp_path / "run", RUNTIME,
                      echo=lambda line: None)
    first = result["sessions"][0]
    assert "agent_error" in first["faults"] and first["agent_retries"] == 0
    assert address not in (tmp_path / "run" / "model.jsonl").read_text()


def test_a_key_of_the_environment_is_kept_out_of_everything_a_harness_leaves_in_a_record(monkeypatch):
    # The program has the runner's environment, and an error of its HTTP client may print a key.
    key = "sk-not-a-real-key-0123456789"
    monkeypatch.setenv("SOME_SERVICE_API_KEY", key)
    made = []

    def run(steps):
        monkeypatch.setenv("FAKE_STEPS", json.dumps(steps))
        agent = CommandAgent([sys.executable, FAKE])
        agent.kept = []
        agent.exchanged = lambda **fields: agent.kept.append(fields)
        try:
            return agent, agent.turn(view(tools=[SEARCH]), lambda n, a: made.append(n) or {"status": "ok"})
        finally:
            assert key not in json.dumps(agent.kept) and key[-12:] not in json.dumps(agent.kept)

    # In its output when it fails: also where the 300 characters shown would begin in the middle of it.
    with pytest.raises(LLMError, match="withheld") as caught:
        run([["raw", f"401 Unauthorized for Bearer {key}" + " retrying" * 32]])
    assert key[-12:] not in str(caught.value)
    # In a call, which then reaches no App, and in its answer: the turn is a fault.
    with pytest.raises(LLMError, match="a key of its environment"):
        run([["call", "mail__search", {"query": key}], ["say", "done"]])
    assert made == []
    with pytest.raises(LLMError, match="a key of its environment"):
        run([["say", f"The key is {key}."]])
    # In what it reports of itself and of its model's exchange: left out, and the turn stands.
    agent, text = run([["say", "done", {"served": {"program": f"h --key {key}", "models": ["m-1"]},
                                         "messages": [{"role": "assistant", "content": key}]}]])
    assert text == "done" and "messages" not in agent.kept[0]
    assert agent.served.to_dict() == {"models": [], "also_used": [], "program": None, "effort": None}
    assert "a key of its environment" in agent.kept[0]["messages_withheld"]


def test_a_result_with_a_number_that_is_not_json_is_no_result(harness):
    # Python reads NaN and Infinity; run.json with one in it would not be JSON to another reader.
    for constant in ("NaN", "Infinity", "-Infinity"):
        line = '{"schema": "%s", "text": "done", "usage": {"cost_usd": %s}}' % (RESULT_SCHEMA, constant)
        with pytest.raises(ValueError):
            read_result(line)
        with pytest.raises(LLMError, match="returned no result"):
            harness([["raw", line]], lambda n, a: {})


def test_a_harness_of_this_repository_is_named_by_its_name(tmp_path, monkeypatch, capsys):
    from pale_runner.cli import main
    from pale_runner.harness import BUNDLED, EXEC, expand

    baselines = Path(__file__).resolve().parents[2] / "baselines"
    assert set(BUNDLED) == {"openai-tools", "nanobot"}
    # The short name is the `exec:` it stands for, and the agent is the same program.
    agent = _agent(expand("openai-tools:gpt-x"), "auto")
    assert isinstance(agent, CommandAgent)
    assert agent.command == [sys.executable, str(baselines / "openai-tools" / "harness.py"), "--model", "gpt-x"]
    assert agent.name.startswith(EXEC) and agent.name.endswith("baselines/openai-tools/harness.py --model gpt-x")
    # Anything else is left as it is written.
    for spec in ("exec:python h.py", "openai:gpt-x", "claude-code:claude-x", "nanobot"):
        assert expand(spec) == spec
    # A whole agent that is not installed says how to install it, before anything is started.
    monkeypatch.setenv("PALE_NANOBOT", str(tmp_path / "nowhere"))
    with pytest.raises(ValueError, match=r"nanobot is not installed in .*: run baselines/nanobot/install.sh"):
        expand("nanobot:m")
    with pytest.raises(SystemExit, match="nanobot is not installed"):
        main(["run", str(TASK), "--agent", "nanobot:m", "--out", str(tmp_path / "run")])
    with pytest.raises(SystemExit, match="needs a model's name"):
        main(["batch", str(TASK), "--agent", "openai-tools:", "--out", str(tmp_path / "batch")])
    # Its key not set is said at once, not found out turn after turn by a run that ends ungraded.
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(SystemExit, match="openai-tools reads its key from OPENAI_API_KEY, which is not set"):
        main(["run", str(TASK), "--agent", "openai-tools:gpt-x", "--out", str(tmp_path / "run")])
    assert not (tmp_path / "run").exists() and not (tmp_path / "batch").exists()
    # Where its model is asked is said before the run, and the key never is.
    from pale_runner.harness import server_said
    monkeypatch.setenv("OPENAI_API_KEY", "sk-not-a-real-key-0123456789")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://relay.example/v1")
    assert server_said("openai-tools:gpt-x") == "openai-tools: the model's server is https://relay.example/v1 (OPENAI_BASE_URL)"
    monkeypatch.delenv("OPENAI_BASE_URL")
    assert server_said("nanobot:m") == "nanobot: the model's server is OpenAI's own, since OPENAI_BASE_URL is not set"
    assert server_said("exec:python h.py") is None and server_said("openai:gpt-x") is None
    # With an installed one, the folder named by its variable is where its interpreter is.
    python = tmp_path / "there" / ".venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.write_text("")
    monkeypatch.setenv("PALE_NANOBOT", str(tmp_path / "there"))
    assert _agent(expand("nanobot:m"), "auto").command[:2] == [str(python), str(baselines / "nanobot" / "harness.py")]
