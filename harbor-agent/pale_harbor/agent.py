"""PALE's runner as an agent of Harbor (docs/harbor.md).

    PYTHONPATH=harbor-agent harbor run -p tasks/shed --agent pale_harbor.agent:PaleAgent -m gpt-4.1

Harbor builds the task's environment (environment/Dockerfile: the world image
with the task in /task, root's alone) and calls run() once. run() starts
`pale-run run` there as root. The runner plays every session of the task's
timeline with the simulated user and the Apps, and starts the harness under
test once per turn as the user pale-agent, who cannot read the task. The
record is written to /logs/agent/pale; the task's tests/test.sh grades it when
Harbor's verifier runs, and its reward is Harbor's.

-m is the model's name as the harness's API takes it (gpt-4.1, not openai/gpt-4.1).

Options (`--ak NAME=VALUE`):
  harness          a harness of this repository: openai-tools (default)
  harness_command  another harness, as a command; `{model}` is replaced by -m
  user             the simulated user's model, PROVIDER:MODEL (default: the rules-only user)
  hint             true for a hinted run: the hint is brought from the task's tests/hints.md
  seed             the runner's seed
  runner_options   more of pale-run run's options, as written (--memory fifo ...)
"""

from __future__ import annotations

import asyncio
import os
import shutil
import tempfile
from pathlib import Path
from typing import Any, Optional

from harbor.agents.base import BaseAgent
from harbor.environments.base import BaseEnvironment
from harbor.models.agent.context import AgentContext

from pale_harbor import commands


class PaleAgent(BaseAgent):
    def __init__(self, logs_dir: Path, model_name: Optional[str] = None, *, harness: str = "openai-tools",
                 harness_command: Optional[str] = None, user: Optional[str] = None, hint: Any = False,
                 seed: Any = None, runner_options: str = "", **kwargs: Any):
        super().__init__(logs_dir, model_name, **kwargs)
        # Checked now, before an environment is built for nothing.
        self._harness = commands.harness_command(harness, model_name, harness_command)
        self._user = user or None
        self._hint = commands.flag(hint)
        self._seed = int(seed) if seed not in (None, "") else None
        self._runner_options = str(runner_options or "")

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

    async def run(self, instruction: str, environment: BaseEnvironment, context: AgentContext) -> None:
        # The instruction is the first session's opening, which the runner
        # takes from the task itself, with the sessions after it.
        if self._hint:
            await self._bring_hint(environment)
        keys = commands.forwarded(self._extra_env, os.environ)
        if keys:
            await self._bring_keys(environment, keys)
        script = commands.run_script(self._harness, self._user, self._hint, self._seed, self._runner_options,
                                     keys=bool(keys))
        try:
            ran = await environment.exec(script, user="root")
        except asyncio.CancelledError:
            # Harbor ended the agent's time. A `docker exec` is not ended with its
            # client: the runner and its harness would go on into the verifier.
            await asyncio.shield(environment.exec(f"rm -f {commands.KEYS}; {commands.KILL_ALL}", user="root"))
            raise
        (Path(self.logs_dir) / "pale-run.txt").write_text(commands.tail(ran.stdout, ran.stderr, keep=200_000),
                                                         encoding="utf-8")
        read = await environment.exec(f"cat {commands.RECORD}/run.json", user="root")
        run = commands.read_json(read.stdout) if read.return_code == 0 else None
        for key, value in commands.summary(run, ran.return_code).items():
            setattr(context, key, value)
        if run is None:
            # No record: nothing for the verifier to grade.
            raise RuntimeError(f"pale-run made no record (exit {ran.return_code}): "
                               + commands.tail(ran.stdout, ran.stderr))

    async def _bring_keys(self, environment: BaseEnvironment, keys: dict) -> None:
        """The keys as a file only root can read in the environment, by Harbor's
        upload: never on a command line. The local copy is private and removed."""
        folder = tempfile.mkdtemp(prefix="pale-keys-")  # 0700
        local = Path(folder) / "keys"
        try:
            local.write_text(commands.keys_file(keys), encoding="utf-8")
            local.chmod(0o600)
            await environment.upload_file(local, commands.KEYS)
        finally:
            shutil.rmtree(folder, ignore_errors=True)
        await environment.exec(f"chown root:root {commands.KEYS} && chmod 0600 {commands.KEYS}", user="root")

    async def _bring_hint(self, environment: BaseEnvironment) -> None:
        """A hinted run needs the task's hint, which is in tests/ and so not in
        the image. It is put where the image's /task/tests points, root's alone."""
        hints = Path(environment.environment_dir).parent / "tests" / "hints.md"
        if not hints.is_file():
            raise RuntimeError(f"hint=true, and the task has no tests/hints.md ({hints})")
        await environment.exec("install -d -m 0700 /tests", user="root")
        await environment.upload_file(hints, "/tests/hints.md")
        await environment.exec("chown -R root:root /tests && chmod -R go-rwx /tests", user="root")
