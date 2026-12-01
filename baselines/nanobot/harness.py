#!/usr/bin/env python3
"""A baseline agent harness: nanobot (https://github.com/HKUDS/nanobot), a
lightweight personal agent, taking the turns of a run through `--agent exec:`
(docs/agent-interface.md). It is driven through nanobot's own Python SDK.

    pale-run run <task> --memory own --agent "exec:baselines/nanobot/.venv/bin/python baselines/nanobot/harness.py --model gpt-5-mini"

What is nanobot's here: its loop, its system prompt, how it holds a
conversation, and with `--memory own` its memory: the files of its workspace
(SOUL.md, USER.md, memory/MEMORY.md, the wiki) and Dream, which rewrites them
from what was said. What is the task's: the tools. baselines/turns.py has the
rules every baseline of this kind keeps; this file is nanobot's part of them.

- Its tools `exec` and the web tools are off in its configuration. Those that
  need its gateway, which does not run here, are taken out (TAKEN_OUT). Its
  file tools stay, kept to its workspace: they are how it writes its memory.
- With `--memory own`, a session of the task is a session of nanobot's. When
  the runner says it has ended, nanobot compacts it into its history and
  Dream runs once, as `/compact` and `/dream` do; its own schedule for Dream
  (every two hours of real time, in the gateway) is off. A conversation from
  before the task, which nanobot never held, is added to its history as text.
- The model is one of an OpenAI-compatible API: the key is read from
  OPENAI_API_KEY and the address from OPENAI_BASE_URL, by nanobot itself from
  its configuration's references to them; neither is written to a file.
  nanobot sends its own `temperature` (0.1) to every model its provider for
  such APIs does not know to have a fixed one. A model that refuses it (the
  newer Claude models do, behind a server of this API) needs
  `--temperature 1`, which sets that setting of nanobot's.

Needs nanobot in its own environment (requirements.txt; Python 3.11 or later).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import turns  # noqa: E402  baselines/turns.py

SERVER = "pale"
# nanobot's tools that act through its gateway (schedules, channels, other
# sessions, background agents, goals it pursues between turns) or outside the
# task (apps on the machine, its own settings).
TAKEN_OUT = ("cron", "message", "send_session_message", "subagent", "create_goal", "update_goal", "run_cli_app", "my")
TOOL_SECONDS = 600  # one tool call; notify_user waits for the person's answer


def configuration(folder: Path, turn: Dict[str, Any], model: str, temperature: Optional[float] = None) -> Path:
    """nanobot's configuration for this turn, in `folder`. It holds no key:
    `${NAME}` is nanobot's own reference to the environment."""
    after = turn.get("phase") == turns.AFTER_SESSION  # no tools then, and no server to read
    entry = {} if after else turns.server(turn)
    config = {
        "providers": {"custom": {"apiKey": "${OPENAI_API_KEY}",
                                 "apiBase": "${OPENAI_BASE_URL}" if os.environ.get("OPENAI_BASE_URL")
                                 else "https://api.openai.com/v1"}},
        "agents": {"defaults": {"model": model, "provider": "custom", "dream": {"enabled": False},
                                **({} if temperature is None else {"temperature": temperature})}},
        "tools": {"web": {"enable": False}, "exec": {"enable": False}, "restrictToWorkspace": True,
                  "mcpServers": {} if after else {
                      SERVER: {"command": entry["command"], "args": entry.get("args", []), "env": entry.get("env", {}),
                               "toolTimeout": TOOL_SECONDS}}},
    }
    path = folder / "config.json"
    path.write_text(json.dumps(config, indent=1), encoding="utf-8")
    return path


def used(usage: Any) -> Optional[Dict[str, Any]]:
    """The tokens nanobot counted for the run, as its SDK gives them."""
    if usage is None:
        return None
    out = {key: getattr(usage, key) for key in ("input_tokens", "output_tokens") if isinstance(getattr(usage, key, None), int)}
    cached = getattr(usage, "cache_read_input_tokens", None)
    if isinstance(cached, int):
        out["cache_read_input_tokens"] = cached
    return out or None


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--model", required=True, help="the model's name as its API takes it")
    parser.add_argument("--temperature", type=float, help="nanobot's `temperature` setting (default: nanobot's own, 0.1)")
    args = parser.parse_args()
    turn = turns.read_turn()
    folder = turns.home(turn, "nanobot")
    os.environ["HOME"] = str(folder)  # nanobot's own files beside its configuration, not the machine's ~/.nanobot

    import nanobot
    from nanobot.nanobot import Nanobot

    from nanobot.utils.helpers import sync_workspace_templates

    # The files nanobot starts a workspace with (SOUL.md, USER.md, AGENTS.md, memory/MEMORY.md), as its
    # own setup makes them; what is there already is left as it is.
    sync_workspace_templates(folder / "workspace", silent=True)
    bot = Nanobot.from_config(configuration(folder, turn, args.model, args.temperature), workspace=folder / "workspace")
    loop = bot._loop  # the SDK's own; Dream and compaction are run on it as nanobot's commands run them
    for name in TAKEN_OUT:
        loop.tools.unregister(name)
    program = f"nanobot {nanobot.__version__}"
    key = f"pale:{turn['session']}"
    try:
        if turn.get("phase") != turns.AFTER_SESSION:
            result = await bot.run(turns.message(turn), session_key=key, ephemeral=turn.get("memory") != turns.OWN)
            if result.error:
                print(f"nanobot: {result.error}", file=sys.stderr)
                return 1
            turns.write_result(result.content or "", used(result.usage), [loop.model], program)
            return 0
        # A conversation has ended: into nanobot's history, then Dream.
        from nanobot.agent.dream import run_dream

        if await bot.sessions.export(key) is not None and (await bot.sessions.export(key)).messages:
            await loop.consolidator.compact_idle_session(key, runtime=await loop.runtime_for_session(
                await loop.sessions.state.get(key)), reason="manual")
        else:
            bot.memory.append_history(turns.transcript(turn), session_key=key)
        dream = await run_dream(loop, commit_prefix=f"dream: after {turn['session']}")
        if dream.error:
            print(f"nanobot: Dream did not complete ({dream.error})", file=sys.stderr)
            return 1
        turns.write_result("", None, [loop.model], program)
        return 0
    finally:
        await bot.aclose()
        (folder / "config.json").unlink(missing_ok=True)  # this turn's wiring, not something nanobot kept


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
