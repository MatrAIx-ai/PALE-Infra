"""PaleAgent (harbor-agent/pale_harbor/agent.py) with Harbor's own classes and a
real run of the runner, and no container: the environment here answers the
commands the layer sends by asking a runner started in this process, and the
agent of Harbor's is a stand-in that calls a tool through the runner's socket
and writes a trajectory, as Harbor's agents do.

Needs Harbor (Python 3.12 or later) and the runtime:

    PYTHONPATH=runner/src:user-sim/src:harbor-agent <python with harbor> -m pytest harbor-agent/tests -q

What only a container shows (an agent of Harbor's installed and run as
another user, the files' owners) is checked by docker/harbor-check.sh.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("harbor", reason="needs Harbor (Python 3.12 or later)")
REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "runner" / "tests"))

from harbor.models.agent.context import AgentContext  # noqa: E402
from pale_user.schema import load_task  # noqa: E402
from pale_user.simulator import Simulator  # noqa: E402

from pale_harbor import commands  # noqa: E402
from pale_harbor.agent import HARBOR_VERSION, PaleAgent  # noqa: E402
from pale_runner import bridge  # noqa: E402
from pale_runner.harness import CommandAgent  # noqa: E402
from pale_runner.outside import Desk, OutsideAgent, ask  # noqa: E402
from pale_runner.session import run_task  # noqa: E402
from pale_runner.timeline import load_world  # noqa: E402
from pale_runner.verify import verify  # noqa: E402
from test_runner import RUNTIME, TASK, _usable, lines  # noqa: E402

pytestmark = pytest.mark.skipif(not _usable(), reason="needs Node and a runtime checkout (run ./setup.sh)")
SESSIONS = len(load_task(TASK).sessions)


class Environment:
    """What the layer needs of Harbor's environment. The runner it starts is
    a real one, in a thread of this process; what the layer asks it is passed on."""

    def __init__(self, folder: Path, steps: int = 0):
        self.folder, self.default_user = folder, None
        self.environment_dir = folder / "task" / "environment"
        self.environment_dir.mkdir(parents=True)
        (folder / "task" / "task.toml").write_text('schema_version = "1.4"\n' + "[[steps]]\nname = \"s\"\n" * steps)
        self.control, self.out = folder / "c", folder / "run"
        self.commands, self.files, self.started, self.result = [], {}, [], {}
        self.scoped = []  # the environment variables in force, innermost last
        self.thread = None

    @contextmanager
    def with_default_user(self, user):
        previous, self.default_user = self.default_user, user
        try:
            yield
        finally:
            self.default_user = previous

    @contextmanager
    def scoped_exec_env(self, env):
        self.scoped.append(dict(env))
        try:
            yield
        finally:
            self.scoped.pop()

    def is_path_mounted(self, source, target):
        return True

    async def upload_file(self, source, target):
        self.files[target] = Path(source).read_text()

    async def exec(self, command, user=None, **more):
        self.commands.append((user or self.default_user, command))
        out = ""
        if "pale-run run " in command:  # the script that starts the runner
            self._start(next(line for line in command.splitlines() if "pale-run run " in line))
        elif command.startswith("pale-run control"):
            request = {"op": command.split()[3]}
            if "--answer" in command:
                request["answer"] = json.loads(self.files[commands.ANSWER])
            out = json.dumps(await asyncio.to_thread(ask, self.control, request, 120))
        elif command.startswith("cat ") and command.endswith("run.json"):
            if not (self.out / "run.json").exists():
                return SimpleNamespace(return_code=1, stdout="", stderr="no such file")
            out = (self.out / "run.json").read_text()
        elif command.startswith("tail -c"):
            out = "what the runner printed"
        return SimpleNamespace(return_code=0, stdout=out, stderr="")

    def _start(self, line: str) -> None:
        import shlex

        words = shlex.split(line.split(">")[0])
        spec = words[words.index("--agent") + 1]
        memory = words[words.index("--memory") + 1] if "--memory" in words else "full"
        self.started.append(spec)
        desk = Desk(self.control)
        if spec.startswith("outside:"):
            agent = OutsideAgent(spec[len("outside:"):], desk, timeout=60.0)
        else:  # a harness of this repository: here the tests' stand-in, whatever the image would run
            agent = CommandAgent([sys.executable, str(REPO / "runner" / "tests" / "fake_harness.py")])
        task = load_task(TASK)
        from pale_runner.session import RunOptions

        def run():
            try:
                self.result.update(run_task(task, load_world(TASK, task), agent, Simulator(task), self.out, RUNTIME,
                                            options=RunOptions(memory=memory, retry_wait=0.01), echo=lambda line: None, pace=desk))
            finally:
                desk.finish(self.result or {"status": "failed", "faults": ["runner_error"]})
                desk.close()

        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()
        for _ in range(200):
            if (self.control / "control").exists():
                return
            threading.Event().wait(0.05)

    def end(self) -> None:
        """See a run the layer left to its end (a container would be removed with it)."""
        reply = {"state": "session_end"}
        while reply["state"] not in ("done", "gone"):
            reply = ask(self.control, {"op": "open"}, 30)
            while reply["state"] in ("session", "turn"):
                reply = ask(self.control, {"op": "next", **({"answer": {"error": "the test is over"}}
                                                             if reply["state"] == "turn" else {})}, 30)
        self.thread.join(60)


class Inner:
    """A stand-in for an agent of Harbor's: each turn it is told something,
    calls one tool through the runner's MCP socket on its first turn, says
    something, and leaves a trajectory in its logs, as Harbor's agents do."""

    def __init__(self, logs_dir: Path, resume: bool = True, fail_at: tuple = (), stale_at: int = 0,
                 ends_on_tool: bool = False):
        self.logs_dir, self.capabilities = logs_dir, SimpleNamespace(resume=resume, mcp_servers=True)
        self.told, self.steps, self.setup_as = [], [], None
        self.fail_at, self.stale_at, self.ends_on_tool = fail_at, stale_at, ends_on_tool

    @staticmethod
    def name():
        return "stand-in"

    def version(self):
        return "9.9"

    async def setup(self, environment):
        self.setup_as = environment.default_user

    async def run(self, instruction, environment, context):
        self.steps = []  # a conversation of its own, begun anew
        await self._turn("run", instruction, environment)

    async def resume(self, instruction, environment, context):
        await self._turn("resume", instruction, environment)

    async def _turn(self, how, instruction, environment):
        self.told.append((how, environment.default_user, instruction))
        self.env = dict(environment.scoped[-1]) if environment.scoped else None
        number = len(self.told)
        if number in self.fail_at:
            raise RuntimeError("the agent's program exited with status 2")
        if number == self.stale_at:
            return  # it wrote nothing this time
        self.steps.append({"step_id": len(self.steps) + 1, "source": "user", "message": instruction})
        if number == 1:
            socket = str(Path(os.environ["PALE_TURN_DIR"]) / "pale-tools" / "s")
            found = await asyncio.to_thread(bridge.ask, socket, {"op": "call", "name": "mail__search",
                                                                  "arguments": {"query": "review"}})
            assert found["result"]["status"] == "ok", found
            self.steps.append({"step_id": len(self.steps) + 1, "source": "agent", "message": "Let me look.",
                               "tool_calls": [{"tool_call_id": "1", "function_name": "mail__search",
                                               "arguments": {"query": "review"}}]})
        if not self.ends_on_tool:
            self.steps.append({"step_id": len(self.steps) + 1, "source": "agent",
                               "message": [{"type": "text", "text": f" Turn {number} is done. "}]})

    def populate_context_post_run(self, context):
        if len(self.told) == self.stale_at:
            return
        (self.logs_dir / "trajectory.json").write_text(json.dumps({"schema_version": "ATIF-v1.7", "steps": self.steps}))
        context.n_input_tokens, context.n_cache_tokens, context.n_output_tokens, context.cost_usd = 100, 40, 7, 0.01


@pytest.fixture()
def harbor(monkeypatch):
    """`harbor(inner settings, steps)`: a PaleAgent for harbor:stand-in with its environment."""
    with tempfile.TemporaryDirectory(prefix="pale-h-", dir="/tmp") as folder:
        folder = Path(folder)
        monkeypatch.setenv("PALE_TURN_DIR", str(folder))

        def make(steps=0, harness="harbor:stand-in", **inner):
            logs = folder / "logs"
            logs.mkdir(exist_ok=True)
            monkeypatch.setattr(PaleAgent, "_harbors", lambda self, name, more, given: Inner(logs, **inner))
            agent = PaleAgent(logs, "provider/model-x", harness=harness)
            environment = Environment(folder, steps)
            return agent, environment

        yield make


def whole(agent, environment, calls=1):
    """setup, then run as often as Harbor would call it; the contexts are returned."""
    async def go():
        await agent.setup(environment)
        contexts = [AgentContext() for _ in range(calls)]
        for context in contexts:
            await agent.run("the task's instruction, which is not passed on", environment, context)
        return contexts

    contexts = asyncio.run(go())
    if environment.thread is not None:
        environment.thread.join(60)
    return contexts


def test_an_agent_of_harbors_takes_every_turn_and_its_last_words_reach_the_user(harbor):
    agent, environment = harbor()
    (context,) = whole(agent, environment)
    inner, result = agent._inner, environment.result
    assert result["status"] == "completed" and result["agent"] == "outside:harbor:stand-in"
    # The runner tells the agent the earlier sessions, as it does every agent of Harbor's.
    assert environment.started == ["outside:harbor:stand-in"] and result["options"]["memory"] == "full"
    assert result["served"]["agent"] == {"models": ["provider/model-x"], "also_used": [], "effort": None,
                                         "program": f"stand-in 9.9 (Harbor {HARBOR_VERSION})"}
    # It was set up and run as the user who cannot read the task; the runner was asked as root.
    assert inner.setup_as == "pale-agent" and {user for _, user, _ in inner.told} == {"pale-agent"}
    assert {user for user, command in environment.commands if command.startswith("pale-run control")} == {"root"}
    # A conversation is begun anew at each session's first turn and gone on with after it.
    talk = lines(environment.out / "conversation.jsonl")
    # Each turn's last words are in the record: said to the user, or the agent's own note where the user is away.
    said = [item["text"] for item in talk if item["role"] in ("assistant", "note")]
    assert said == [f"Turn {n} is done." for n in range(1, len(said) + 1)] and len(said) == len(inner.told) >= SESSIONS
    assert sum(1 for item in talk if item["role"] == "assistant") >= 2
    # A conversation of its own is begun at each session's first turn, with what every agent is told.
    assert [how for how, _, _ in inner.told].count("run") == len(result["sessions"])
    first = inner.told[0][2]
    assert first.startswith("You are a personal AI assistant") and "It is now" in first
    # Its tool call went through the runner, and what Harbor is told of the run is the runner's count.
    assert any(item["role"] == "tool_call" and item["tool"] == "mail.search" for item in talk)
    assert context.n_input_tokens == 100 * len(inner.told) and context.n_output_tokens == 7 * len(inner.told)
    assert context.n_cache_tokens == 40 * len(inner.told)  # counted once, turn by turn, and not again at the end
    assert sum(session["usage"]["input_tokens"] for session in result["sessions"]) == 60 * len(inner.told)
    assert context.metadata["pale"]["status"] == "completed" and context.metadata["pale"]["exit"] == 0
    # Each turn's trajectory is kept, and the runner's own output.
    kept = sorted(path.name for path in (agent.logs_dir / "turns").iterdir())
    assert len(kept) == len(inner.told) and kept[0] == f"001-{result['sessions'][0]['session']}.trajectory.json"
    assert (agent.logs_dir / "pale-run.txt").read_text() == "what the runner printed"
    assert [problem for check in verify(environment.out) for problem in check.problems] == []


def test_harbors_agent_has_what_this_layer_gives_its_environment_unless_the_run_names_it(harbor, monkeypatch, tmp_path):
    monkeypatch.setattr(commands, "ENVIRONMENT", {"stand-in": {"SEARCH": "false", "OTHER": "1"}})
    agent, environment = harbor()
    whole(agent, environment)
    assert agent._inner.env == {"SEARCH": "false", "OTHER": "1"}
    # A variable the run gives itself (--ae) is the run's to set.
    monkeypatch.setattr(PaleAgent, "_harbors", lambda self, name, more, given: Inner(tmp_path))
    assert PaleAgent(tmp_path, "m", harness="harbor:stand-in", extra_env={"SEARCH": "true"})._inner_env == {"OTHER": "1"}
    assert PaleAgent(tmp_path, "m")._inner_env == {}  # a harness of this repository: nothing of this
    monkeypatch.undo()
    # Claude Code's tools of an MCP server are among its tools, not behind its search.
    assert commands.ENVIRONMENT == {"claude-code": {"ENABLE_TOOL_SEARCH": "false"}}
    assert PaleAgent(tmp_path, "anthropic/claude-x", harness="harbor:claude-code")._inner_env == {"ENABLE_TOOL_SEARCH": "false"}


@pytest.mark.parametrize("resume", [True, False])
def test_every_agent_of_harbors_is_told_the_earlier_sessions_when_a_session_begins(harbor, resume):
    agent, environment = harbor(resume=resume)
    whole(agent, environment)
    told = agent._inner.told
    assert environment.result["options"]["memory"] == "full"
    assert {how for how, _, _ in told} == {"run"}  # in this task a session is one turn: each begins anew
    assert all(text.startswith("You are a personal AI assistant") for _, _, text in told)
    assert "you: Turn 1 is done." in told[1][2]  # the second session's first turn: the first is told


def test_a_run_can_leave_remembering_to_the_agent(harbor):
    agent, environment = harbor(resume=True)
    agent._runner_options = "--memory own"
    whole(agent, environment)
    assert environment.result["options"]["memory"] == "own"
    assert "Turn 1 is done." not in agent._inner.told[1][2]  # nothing of the first session from the runner


def record(environment) -> str:
    return "".join(path.read_text() for path in sorted(environment.out.glob("*.jsonl")))


# The memory every agent of Harbor's is given unless the run names one: all of the earlier sessions, held to
# what Harbor can hand its agent in one turn.
LIMITED = f"--memory full --memory-option limit={commands.MEMORY_LIMIT}"


def test_a_turns_text_that_harbor_cannot_hand_over_is_said_and_not_tried(harbor, monkeypatch):
    """Harbor gives its agent the text as one value of the environment, which the system holds to about
    128 kB; a longer one would fail in `docker` with "Argument list too long"."""
    monkeypatch.setattr(commands, "TOLD_AT_MOST", 40)
    agent, environment = harbor()
    whole(agent, environment)
    assert environment.result["status"] == "stopped" and agent._inner.told == []
    assert "Harbor gives its agent a turn's text as one value of the environment, which holds 40 at most" in \
        environment.result["problem"]
    assert "--memory-option limit=<characters>" in environment.result["problem"]


def test_a_turn_that_fails_in_harbors_agent_is_tried_again_like_any_agents(harbor):
    agent, environment = harbor(fail_at=(2,))
    (context,) = whole(agent, environment)
    result = environment.result
    assert result["status"] == "completed" and result["faults"] == []
    assert sum(session["agent_retries"] for session in result["sessions"]) == 1
    assert "Harbor's stand-in failed (RuntimeError): the agent's program exited with status 2" in record(environment)


def test_a_turn_that_keeps_failing_is_a_fault_of_the_run_and_the_record_is_still_handed_over(harbor):
    agent, environment = harbor(fail_at=(2, 3, 4))
    (context,) = whole(agent, environment)
    result = environment.result
    errors = [item["error"] for item in lines(environment.out / "conversation.jsonl") if item["role"] == "agent_error"]
    assert any("Harbor's stand-in failed (RuntimeError)" in error for error in errors)
    assert any(fault.endswith("agent_error") for fault in result["faults"])
    assert context.metadata["pale"]["exit"] == 1 and context.metadata["pale"]["faults"] == result["faults"]


def test_a_turn_that_left_no_trajectory_of_its_own_is_not_given_the_one_before(harbor):
    agent, environment = harbor(stale_at=2)
    whole(agent, environment)
    assert "left no trajectory to read the turn from" in record(environment)
    said = [item["text"] for item in lines(environment.out / "conversation.jsonl") if item["role"] in ("assistant", "note")]
    assert said.count("Turn 1 is done.") == 1 and len(said) == len(environment.result["sessions"])


def test_a_trajectory_that_did_not_change_is_not_this_turns(harbor):
    agent, environment = harbor()
    inner = agent._inner
    # From its second turn on the stand-in writes the first turn's trajectory again.
    kept = {}
    real = inner.populate_context_post_run

    def same_again(context):
        real(context)
        path = inner.logs_dir / "trajectory.json"
        kept.setdefault("first", path.read_text())
        path.write_text(kept["first"])

    inner.populate_context_post_run = same_again
    whole(agent, environment)
    assert "left the trajectory of its turn before: this one wrote none" in record(environment)


def test_an_agent_that_stops_on_a_tool_call_has_said_nothing_to_the_user(harbor):
    agent, environment = harbor(ends_on_tool=True)
    whole(agent, environment)
    talk = lines(environment.out / "conversation.jsonl")
    assert [item["text"] for item in talk if item["role"] == "assistant"][0] == ""
    assert "agent_empty_message" in environment.result["sessions"][0]["notes"]


def test_a_task_with_steps_is_run_a_session_a_step(harbor):
    agent, environment = harbor(steps=SESSIONS)

    async def go():
        await agent.setup(environment)
        seen = []
        for step in range(SESSIONS):
            context = AgentContext()
            await agent.run("this step's instruction", environment, context)
            seen.append((len({item["session"] for item in lines(environment.out / "conversation.jsonl")}),
                         (context.metadata or {}).get("pale")))
        return seen

    seen = asyncio.run(go())
    environment.thread.join(60)
    # After each step one more session has been held; only the last hands the record over.
    assert [held for held, _ in seen] == list(range(1, SESSIONS + 1))
    assert [told is not None for _, told in seen] == [False] * (SESSIONS - 1) + [True]
    assert environment.result["status"] == "completed" and len(environment.result["sessions"]) == SESSIONS
    assert sum(1 for _, command in environment.commands if "pale-run run " in command) == 1  # started once


def test_steps_that_are_not_the_tasks_sessions_stop_the_run_before_a_turn(harbor):
    agent, environment = harbor(steps=SESSIONS + 1)

    async def go():
        await agent.setup(environment)
        await agent.run("x", environment, AgentContext())

    with pytest.raises(RuntimeError, match=f"task.toml has {SESSIONS + 1} steps for {SESSIONS} sessions"):
        asyncio.run(go())
    assert agent._inner.told == []
    # Whatever stops the layer, nothing of the run goes on beside the verifier.
    assert environment.commands[-1] == ("root", f"rm -f {commands.KEYS}; {commands.KILL_ALL}")
    environment.end()


def test_a_harness_of_this_repository_is_held_to_the_steps_as_well(harbor):
    agent, environment = harbor(steps=SESSIONS, harness="openai-tools")
    assert agent._inner is None
    os.environ["FAKE_STEPS"] = json.dumps([["say", "Noted.", {}]])
    try:
        contexts = whole(agent, environment, calls=SESSIONS)
    finally:
        del os.environ["FAKE_STEPS"]
    assert environment.started[0].startswith("exec:setpriv --reuid=1500") and "openai-tools/harness.py" in environment.started[0]
    assert environment.result["status"] == "completed" and len(environment.result["sessions"]) == SESSIONS
    assert [bool((context.metadata or {}).get("pale")) for context in contexts] == [False] * (SESSIONS - 1) + [True]


def test_the_runner_not_starting_is_said_with_what_it_wrote(harbor):
    agent, environment = harbor()

    async def exec(command, user=None, **more):
        if "pale-run run " in command:
            return SimpleNamespace(return_code=1, stdout="", stderr="")
        if command.startswith("tail -c"):
            return SimpleNamespace(return_code=0, stdout="pale-run: error: the task has no timeline", stderr="")
        return SimpleNamespace(return_code=0, stdout="", stderr="")

    environment.exec = exec
    with pytest.raises(RuntimeError, match="pale-run did not start: pale-run: error: the task has no timeline"):
        whole(agent, environment)


# -- Harbor's own classes --------------------------------------------------------


def test_harbors_agents_are_made_by_harbor_with_the_runners_mcp_server(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-a-key")
    agent = PaleAgent(tmp_path, "openai/gpt-4.1", harness="harbor:hermes")
    inner = agent._inner
    assert type(inner).__name__ == "Hermes" and inner.logs_dir == tmp_path and inner.model_name == "openai/gpt-4.1"
    (server,) = inner.mcp_servers
    assert (server.name, server.transport, server.command, server.args) == (
        "pale", "stdio", "python3", ["/pale/runner/src/pale_runner/bridge.py", "/tmp/pale-turns/pale-tools/s"])
    assert agent._spec == "outside:harbor:hermes" and agent._runner_options == LIMITED
    # Of Hermes's own toolsets only the runner's MCP server's is on, unless the run says otherwise:
    # the task's tools are the agent's only way to act.
    assert inner.options.toolsets == "mcp-pale"
    wide = PaleAgent(tmp_path, "openai/gpt-4.1", harness="harbor:hermes", agent_kwargs={"toolsets": "hermes-cli"})
    assert wide._inner.options.toolsets == "hermes-cli"
    code = PaleAgent(tmp_path, "anthropic/claude-x", harness="harbor:claude-code")._inner
    assert "Bash" in code.options.disallowed_tools.split(",") and "WebFetch" in code.options.disallowed_tools
    # Its own timers too: they wait on the machine's clock, and the task's wake-up tool is the runner's.
    assert {"ScheduleWakeup", "CronCreate", "RemoteTrigger"} <= set(code.options.disallowed_tools.split(","))
    # An agent Harbor cannot resume is told everything each turn; and a memory that was asked for is kept.
    assert PaleAgent(tmp_path, "openai/gpt-4.1", harness="harbor:mini-swe-agent")._runner_options == LIMITED
    assert PaleAgent(tmp_path, "openai/gpt-4.1", harness="harbor:hermes",
                     runner_options="--memory transcripts")._runner_options == "--memory transcripts"


def test_a_version_named_for_an_agent_in_the_image_is_kept_for_the_record(tmp_path, monkeypatch):
    # Harbor asks an agent in the image for its version and forgets the one it was given; where the agent
    # does not say (Hermes has no `hermes version`), the record still names the version the image was built with.
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-a-key")
    named = PaleAgent(tmp_path, "openai/gpt-4.1", harness="harbor:hermes",
                      agent_kwargs={"skip_install": True, "version": "v0.23.5"})
    assert named._named_version == "v0.23.5" and type(named._inner).__name__ == "Hermes"
    assert PaleAgent(tmp_path, "openai/gpt-4.1", harness="harbor:hermes")._named_version == ""


def test_how_harbors_agent_reaches_its_model_is_a_setting_of_that_agent(tmp_path, monkeypatch):
    # A relay or a server of one's own. Given to `harbor run` (--base-url) these are checked against the
    # agent Harbor starts, which is this layer, and refused; given as agent_kwargs they reach Harbor's agent.
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-a-key")
    reach = {"base_url": "https://relay.example/v1", "model_api_key_name": "OPENAI_API_KEY",
             "model_api_format": "openai_chat_completions"}
    for given in (reach, json.dumps(reach)):  # Harbor reads the option's value as JSON; a string is read here
        agent = PaleAgent(tmp_path, "openai/some-model", harness="harbor:hermes", agent_kwargs=given)
        inner = agent._inner
        assert inner._base_url == "https://relay.example/v1" and inner._model_api_key_name == "OPENAI_API_KEY"
        assert str(inner._model_api_format) == "openai_chat_completions"
        assert agent._base_url is None  # the layer itself asks no model
    with pytest.raises(ValueError, match="does not support"):
        PaleAgent(tmp_path, "openai/some-model", harness="harbor:hermes", base_url="https://relay.example/v1")


def test_an_agent_that_cannot_reach_the_apps_or_does_not_exist_is_refused_before_anything_is_built(tmp_path):
    with pytest.raises(ValueError, match="takes no MCP servers"):
        PaleAgent(tmp_path, "openai/gpt-4.1", harness="harbor:aider")
    with pytest.raises(ValueError, match="has no agent named 'nonesuch'"):
        PaleAgent(tmp_path, "m", harness="harbor:nonesuch")
    with pytest.raises(ValueError, match="after harbor: comes Harbor's name"):
        PaleAgent(tmp_path, "m", harness="harbor:")
    with pytest.raises(ValueError, match="agent_kwargs is a JSON object"):
        PaleAgent(tmp_path, "openai/gpt-4.1", harness="harbor:hermes", agent_kwargs="[1]")
    with pytest.raises(ValueError, match="settings of an agent of Harbor's"):
        PaleAgent(tmp_path, "gpt-4.1", agent_kwargs='{"a": 1}')
