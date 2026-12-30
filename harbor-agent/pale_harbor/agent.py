"""PALE's runner in Harbor, and the agent under test beside it (docs/harbor.md).

    PYTHONPATH=harbor-agent harbor run -p tasks/shed -a pale_harbor.agent:PaleAgent \\
        -m openai/gpt-4.1 --ak harness=harbor:hermes          # an agent of Harbor's
    PYTHONPATH=harbor-agent harbor run -p tasks/shed -a pale_harbor.agent:PaleAgent \\
        -m gpt-4.1                                            # a harness of this repository

Harbor builds the task's environment (environment/Dockerfile: the world image
with the task in /task, root's alone). This class starts `pale-run run` there
as root and leaves it running for the whole task: the runner plays every
session of the task's timeline with the simulated user and the Apps. When the
run is over its record is put in /logs/agent/pale, which the task's
tests/test.sh grades when Harbor's verifier runs. The agent under test runs as the user
pale-agent, who cannot read the task:

- `harness=harbor:<name>`: an agent of Harbor's own (hermes, claude-code,
  openclaw, mini-swe-agent, ...; it must take MCP servers). Harbor's class
  for it installs it and starts it; this class calls that class once for each
  turn the runner hands out, with the runner's MCP server as its tools, and
  gives the runner the text that ended the turn, read from the trajectory
  Harbor writes of it. What the user answers comes with the next turn. -m is
  the model as Harbor's agent takes it (openai/gpt-4.1).
- any other `harness`: a harness of this repository (the agents Harbor has
  none of), which the runner starts itself once per turn. -m is the model's
  name as the harness's API takes it (gpt-4.1).

A task with steps (`[[steps]]` in task.toml, one for each session the author
wrote: `pale-run lifepack steps`) is run a session a step: Harbor calls run()
for each, and the runner waits in between. A task without is run in one go.

Options (`--ak NAME=VALUE`):
  harness          harbor:<name>, or a harness of this repository: openai-tools (default), nanobot
  harness_command  another harness of this kind, as a command; `{model}` is replaced by -m
  agent_kwargs     for harbor:<name>: more settings of Harbor's agent, as a JSON object. Unless given
                   there, an agent is kept to the task's tools where a setting of it does that
                   (commands.SETTINGS: Hermes's toolsets)
  user             the simulated user's model, PROVIDER:MODEL (default: the rules-only user)
  hint             true for a hinted run: the hint is brought from the task's tests/hints.md
  seed             the runner's seed
  runner_options   more of pale-run run's options, as written (--memory fifo ...)
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import tempfile
from pathlib import Path
from typing import Any, Dict, Optional

from harbor.agents.base import BaseAgent
from harbor.environments.base import BaseEnvironment
from harbor.models.agent.context import AgentContext

from pale_harbor import commands

try:
    from importlib.metadata import version as _installed

    HARBOR_VERSION = _installed("harbor")
except Exception:  # noqa: BLE001  a Harbor run from its source
    HARBOR_VERSION = "unknown"


class PaleAgent(BaseAgent):
    def __init__(self, logs_dir: Path, model_name: Optional[str] = None, *, harness: str = "openai-tools",
                 harness_command: Optional[str] = None, agent_kwargs: Any = None, user: Optional[str] = None,
                 hint: Any = False, seed: Any = None, runner_options: str = "", **kwargs: Any):
        super().__init__(logs_dir, model_name, **kwargs)
        # Checked now, before an environment is built for nothing.
        self._spec = commands.agent_spec(harness, model_name, harness_command)
        self._inner: Optional[BaseAgent] = None
        self._named_version = ""
        if commands.is_harbor(harness):
            self._inner = self._harbors(commands.harbor_name(harness), agent_kwargs, kwargs)
        elif agent_kwargs:
            raise ValueError("agent_kwargs are settings of an agent of Harbor's: give harness=harbor:<name>")
        self._user = user or None
        self._hint = commands.flag(hint)
        self._seed = int(seed) if seed not in (None, "") else None
        self._runner_options = str(runner_options or "")
        if self._inner is not None and not any(word == "--memory" or word.startswith("--memory=")
                                               for word in self._runner_options.split()):
            # Every agent of Harbor's is told the earlier sessions by the runner, the same for all: as
            # Harbor runs them, none of those tried keeps anything from one session to the next (it turns
            # Hermes's memory off). `--memory own` is for an agent whose own memory is to be measured.
            # Harbor gives its agent a turn's text as one value of the environment, which the system holds
            # to about 128 kB (commands.TOLD_AT_MOST): beyond the limit here the oldest tool results are
            # left out, said so, and the agent finds them in the Apps again.
            self._runner_options = (f"{self._runner_options} --memory full "
                                    f"--memory-option limit={commands.MEMORY_LIMIT}").strip()
        # What Harbor's agent has in its environment beside what Harbor gives it (commands.ENVIRONMENT).
        self._inner_env = {name: value for name, value in
                           commands.ENVIRONMENT.get(self._inner.name() if self._inner is not None else "", {}).items()
                           if name not in self._extra_env}
        self._steps = 0  # the task's steps, known once there is an environment (setup)
        self._started = False
        self._opened = 0  # sessions begun
        self._turns = 0
        self._last_digest: Optional[str] = None

    def _harbors(self, name: str, agent_kwargs: Any, given: Dict[str, Any]) -> BaseAgent:
        """Harbor's own agent of this name, made as Harbor makes it, with the
        runner's MCP server as its tools beside any the task names."""
        from harbor.agents.factory import AgentFactory
        from harbor.models.agent.name import AgentName
        from harbor.models.task.config import MCPServerConfig

        if name not in AgentName.values():
            raise ValueError(f"Harbor {HARBOR_VERSION} has no agent named '{name}'")
        more = json.loads(agent_kwargs) if isinstance(agent_kwargs, str) and agent_kwargs.strip() else agent_kwargs
        if more is not None and not isinstance(more, dict):
            raise ValueError("agent_kwargs is a JSON object, such as '{\"version\": \"1.2.3\"}'")
        # The version the run was told the agent has. Harbor asks the agent itself, and forgets this one when the
        # agent was put in the image (skip_install): it is kept here for the record when the agent does not say.
        self._named_version = str((more or {}).get("version") or "")
        servers = [*(given.get("mcp_servers") or []),
                   MCPServerConfig(name=commands.MCP_SERVER, transport="stdio", command=commands.MCP_COMMAND,
                                   args=list(commands.MCP_ARGS))]
        inner = AgentFactory.create_agent_from_name(
            AgentName(name), logs_dir=self.logs_dir, model_name=self.model_name,
            **{**commands.SETTINGS.get(name, {}), **given, **(more or {}), "mcp_servers": servers})
        if not inner.capabilities.mcp_servers:
            raise ValueError(f"Harbor's agent '{name}' takes no MCP servers, and the task's Apps are reached "
                             "through one: it cannot be run on a PALE task")
        return inner

    @staticmethod
    def name() -> str:
        return "pale"

    def version(self) -> str:
        return commands.VERSION

    async def setup(self, environment: BaseEnvironment) -> None:
        found = await environment.exec(commands.SETUP_CHECK, user="root")
        if found.return_code != 0:
            raise RuntimeError("the task's environment is not a task image of PALE's world image "
                               "(environment/Dockerfile, docs/harbor.md): " + commands.tail(found.stdout, found.stderr))
        toml = Path(environment.environment_dir).parent / "task.toml"
        self._steps = commands.steps(toml.read_text(encoding="utf-8")) if toml.is_file() else 0
        if self._inner is not None:
            # Harbor's agent installs itself and runs as the user who cannot read the task.
            await environment.exec("\n".join(["set -u", *commands._logs(shared=True)]), user="root")
            with environment.with_default_user(commands.AGENT_USER), environment.scoped_exec_env(self._inner_env):
                await self._inner.setup(environment)

    async def run(self, instruction: str, environment: BaseEnvironment, context: AgentContext) -> None:
        # The instruction is not passed on: what the user says in each session is the
        # task's, and the runner takes it from there.
        try:
            if not self._started:
                await self._start(environment)
            done = await self._drive(environment, context)
        except BaseException:
            # Harbor ended the agent's time, or the run cannot go on. A `docker exec` is not ended
            # with its client: the runner and the agent would go on into the verifier.
            await asyncio.shield(environment.exec(f"rm -f {commands.KEYS}; {commands.KILL_ALL}", user="root"))
            raise
        if done is not None:
            await self._finish(environment, context)

    async def resume(self, instruction: str, environment: BaseEnvironment, context: AgentContext) -> None:
        # A later step of a task with steps: the run goes on where it stands, whatever Harbor calls it.
        await self.run(instruction, environment, context)

    # -- the runner ---------------------------------------------------------------

    async def _start(self, environment: BaseEnvironment) -> None:
        if self._hint:
            await self._bring_hint(environment)
        keys = commands.forwarded(self._extra_env, os.environ)
        if keys:
            await self._bring_keys(environment, keys)
        script = commands.start_script(self._spec, self._user, self._hint, self._seed, self._runner_options,
                                       keys=bool(keys), shared_logs=self._inner is not None,
                                       shell=f"Harbor {HARBOR_VERSION}")
        started = await environment.exec(script, user="root")
        self._started = True
        if started.return_code != 0:
            raise RuntimeError("pale-run did not start: " + await self._output(environment))

    async def _ask(self, environment: BaseEnvironment, operation: str,
                   answer: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """One question to the runner, and its reply."""
        if answer is not None:
            await self._upload(environment, json.dumps(answer, ensure_ascii=False), commands.ANSWER)
        asked = await environment.exec(commands.control_command(operation, answer is not None), user="root")
        reply = commands.reply(asked.stdout)
        if reply["state"] in ("gone", "error"):
            raise RuntimeError(f"the runner did not answer '{operation}' ({reply.get('error') or 'it is not there'}): "
                               + await self._output(environment))
        return reply

    async def _drive(self, environment: BaseEnvironment, context: AgentContext) -> Optional[Dict[str, Any]]:
        """Let sessions begin and see each to its end: in a task with steps,
        up to the next session its author wrote, which is the next step's; in
        any other, all of them. Returns the runner's last word when the run is
        over, and None when it goes on in a later step."""
        while True:
            event = await self._ask(environment, "open")
            if event["state"] == "session":
                self._opened += 1
                if self._steps and self._opened == 1 and len(event.get("sessions") or []) != self._steps:
                    raise RuntimeError(f"task.toml has {self._steps} steps for {len(event.get('sessions') or [])} "
                                       "sessions: write them again with `pale-run lifepack steps` (docs/harbor.md)")
                answer: Optional[Dict[str, Any]] = None
                while True:
                    event = await self._ask(environment, "next", answer)
                    if event["state"] != "turn":
                        break
                    answer = await self._take(event, environment, context)
            if event["state"] == "done":
                return event
            if event["state"] != "session_end":
                raise RuntimeError(f"the runner answered '{event['state']}' where a session's end was expected")
            if self._steps and event.get("then") == "session":
                return None

    async def _finish(self, environment: BaseEnvironment, context: AgentContext) -> None:
        """The run is over: its record is handed to Harbor, and Harbor told what it came to."""
        await environment.exec(commands.finish(), user="root")
        (Path(self.logs_dir) / "pale-run.txt").write_text(await self._output(environment, keep=200_000),
                                                         encoding="utf-8")
        read = await environment.exec(f"cat {commands.RECORD}/run.json", user="root")
        run = commands.read_json(read.stdout) if read.return_code == 0 else None
        code = 0 if run and run.get("status") == "completed" and not run.get("faults") else 1
        for key, value in commands.summary(run, code).items():
            # The tokens of an agent of Harbor's were counted turn by turn, into the step each turn was in.
            if key == "metadata" or self._inner is None:
                setattr(context, key, value)
        if run is None:
            # No record: nothing for the verifier to grade.
            raise RuntimeError("pale-run made no record: " + await self._output(environment))

    async def _output(self, environment: BaseEnvironment, keep: int = 2000) -> str:
        shown = await environment.exec(f"tail -c {int(keep)} {commands.OUTPUT} 2>/dev/null", user="root")
        return commands.tail(shown.stdout, keep=keep) or "(it wrote nothing)"

    # -- a turn of Harbor's agent ---------------------------------------------------

    async def _take(self, turn: Dict[str, Any], environment: BaseEnvironment,
                    context: AgentContext) -> Dict[str, Any]:
        """Have Harbor's agent take the turn the runner handed out, and return
        the turn's result for the runner: the text that ended it, what it
        used, who answered. A turn that failed is returned as its error."""
        inner = self._inner
        assert inner is not None
        self._turns += 1
        text, goes_on = commands.instruction(turn, bool(inner.capabilities.resume))
        text = commands.told(text, inner.name())
        size = len(text.encode("utf-8"))
        if size > commands.TOLD_AT_MOST:
            return {"error": f"what {inner.name()} is told for this turn is {size} bytes, and Harbor gives its agent a "
                             f"turn's text as one value of the environment, which holds {commands.TOLD_AT_MOST} at most. "
                             "Give the run a memory that shows less (runner_options=--memory full --memory-option "
                             "limit=<characters>, or --memory fifo, rag, search)"}
        trajectory = Path(self.logs_dir) / "trajectory.json"
        trajectory.unlink(missing_ok=True)  # only this turn's is read below
        used = AgentContext()
        try:
            with environment.with_default_user(commands.AGENT_USER), environment.scoped_exec_env(self._inner_env):
                await (inner.resume if goes_on else inner.run)(instruction=text, environment=environment, context=used)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001  whatever Harbor's agent raised: the turn failed, the run goes on
            return {"error": f"Harbor's {inner.name()} failed ({exc.__class__.__name__}): {str(exc)[-400:]}"}
        try:
            await self._collect(environment)
            inner.populate_context_post_run(used)
            written = json.loads(trajectory.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            return {"error": f"Harbor's {inner.name()} left no trajectory to read the turn from "
                             f"({exc.__class__.__name__})"}
        mark = commands.digest(written)
        if mark == self._last_digest:
            return {"error": f"Harbor's {inner.name()} left the trajectory of its turn before: this one wrote none"}
        self._last_digest = mark
        shutil.copyfile(trajectory, self._turn_file(turn))
        self._count(context, used)
        return {"schema": "pale.turn-result/0.1", "text": commands.last_words(written) or self._submitted(),
                "usage": commands.usage(used.n_input_tokens, used.n_cache_tokens, used.n_output_tokens, used.cost_usd),
                "served": {"models": [self.model_name] if self.model_name else [],
                           "program": f"{inner.name()} {inner.version() or self._named_version or 'unknown'} "
                                      f"(Harbor {HARBOR_VERSION})"}}

    def _submitted(self) -> str:
        """For an agent whose turn ends by handing something in, not by a text: what it handed in."""
        name = commands.SUBMITS.get(self._inner.name())
        try:
            return commands.submitted(json.loads((Path(self.logs_dir) / name).read_text(encoding="utf-8"))) if name else ""
        except (OSError, ValueError):
            return ""

    def _turn_file(self, turn: Dict[str, Any]) -> Path:
        """Where a turn's trajectory is kept: Harbor's own file holds the last one only."""
        folder = Path(self.logs_dir) / "turns"
        folder.mkdir(parents=True, exist_ok=True)
        return folder / f"{self._turns:03d}-{turn.get('session')}.trajectory.json"

    @staticmethod
    def _count(context: AgentContext, used: AgentContext) -> None:
        """Add a turn's use to what Harbor is told of the step."""
        for field in ("n_input_tokens", "n_cache_tokens", "n_output_tokens", "cost_usd"):
            value = getattr(used, field, None)
            if value is not None:
                setattr(context, field, (getattr(context, field, None) or 0) + value)

    async def _collect(self, environment: BaseEnvironment) -> None:
        """What Harbor's agent wrote in its log folder, where Harbor's own code
        reads it: on the host. The record beside it is left where it is."""
        from harbor.models.trial.paths import EnvironmentPaths

        source = EnvironmentPaths.agent_dir
        await environment.exec(commands.readable(), user="root")
        if not environment.is_path_mounted(source, Path(self.logs_dir)):
            record = commands.RECORD.rsplit("/", 1)[1]
            await environment.download_dir_filtered(source_dir=source.as_posix(), target_dir=Path(self.logs_dir),
                                                    include=None, exclude=[record, f"{record}/*", f"{record}/**"])

    # -- what is brought to the environment --------------------------------------------

    async def _upload(self, environment: BaseEnvironment, text: str, target: str) -> None:
        """A file only root can read in the environment, by Harbor's upload:
        never on a command line. The local copy is private and removed."""
        folder = tempfile.mkdtemp(prefix="pale-")  # 0700
        local = Path(folder) / "file"
        try:
            local.write_text(text, encoding="utf-8")
            local.chmod(0o600)
            await environment.upload_file(local, target)
        finally:
            shutil.rmtree(folder, ignore_errors=True)
        await environment.exec(f"chown root:root {target} && chmod 0600 {target}", user="root")

    async def _bring_keys(self, environment: BaseEnvironment, keys: dict) -> None:
        await self._upload(environment, commands.keys_file(keys), commands.KEYS)

    async def _bring_hint(self, environment: BaseEnvironment) -> None:
        """A hinted run needs the task's hint, which is in tests/ and so not in
        the image. It is put where the image's /task/tests points, root's alone."""
        hints = Path(environment.environment_dir).parent / "tests" / "hints.md"
        if not hints.is_file():
            raise RuntimeError(f"hint=true, and the task has no tests/hints.md ({hints})")
        await environment.exec("install -d -m 0700 /tests", user="root")
        await environment.upload_file(hints, "/tests/hints.md")
        await environment.exec("chown -R root:root /tests && chmod -R go-rwx /tests", user="root")
