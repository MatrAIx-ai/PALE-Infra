#!/usr/bin/env python3
"""A baseline agent harness: the Claude Agent SDK, run by the runner once per
turn through `--agent exec:` (docs/agent-interface.md).

    pale-run run <task> --agent "exec:<python> baselines/claude-agent-sdk/harness.py --model claude-sonnet-5-5"

What it does in a turn: it reads the turn on its standard input, gives the
model the runner's reference prompt, lets the SDK's own agent loop call the
task's tools through the MCP server the runner names in PALE_MCP_CONFIG, and
writes the turn result. The model has none of the SDK's built-in tools (no
files, no shell, no web), no settings of the machine and no saved session.

The SDK runs the Claude Code program underneath (version 2.1.330 bundled with
SDK 0.2.187), the same program as the runner's own `claude-code:` agent. So
this baseline differs from that agent in the loop that drives the program,
not in the program, and it shares that program's addition to the system
prompt (the real date and the signed-in account); the model is told about it
in the same words the runner's agent uses.
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import json
import os
import sys
from typing import Any, Dict, List

from claude_agent_sdk import (AssistantMessage, ClaudeAgentOptions, ResultMessage, SystemMessage, UserMessage,
                              query)

RESULT_SCHEMA = "pale.turn-result/0.1"
EFFORTS = ("low", "medium", "high", "xhigh", "max")
USAGE_KEYS = ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")

# The same words as runner/src/pale_runner/agent.py (_PROGRAM), for the same reason.
PROGRAM_NOTE = """\
The program that runs you adds a section named Environment to these instructions, and may add an \
email address. They describe the machine this runs on and the account that runs it, and have \
nothing to do with {owner}. That date is not the present, and that address is not {owner}'s or \
anyone's {owner} knows: do not use or mention either. The present is the time stated at the start \
of each message you receive."""


def _blocks(content: Any) -> Any:
    """Content blocks as plain data, without the provider's seal on thinking."""
    if not isinstance(content, list):
        return content
    out = []
    for block in content:
        data = dataclasses.asdict(block) if dataclasses.is_dataclass(block) else block
        if isinstance(data, dict):
            data = {key: value for key, value in data.items() if key != "signature"}
            data["type"] = type(block).__name__
        out.append(data)
    return out


async def take_turn(turn: Dict[str, Any], model: str, effort: str | None, program: str | None) -> Dict[str, Any]:
    options = ClaudeAgentOptions(
        tools=[],  # none of the built-in tools
        allowed_tools=[f"mcp__{turn['mcp_server']}"],  # every tool of the runner's server, and nothing else
        permission_mode="dontAsk",  # a tool that is not allowed is refused, never asked about
        system_prompt=turn["prompt"]["system"] + "\n\n" + PROGRAM_NOTE.format(owner=turn["owner"]),
        mcp_servers=os.environ["PALE_MCP_CONFIG"],
        strict_mcp_config=True,
        setting_sources=[],
        model=model,
        effort=effort,
        cwd=os.getcwd(),  # the runner starts the harness in an empty directory
        cli_path=program,
    )
    models: set = set()
    also: List[str] = []
    version = None
    messages: List[Dict[str, Any]] = []
    result: ResultMessage | None = None
    async for message in query(prompt=turn["prompt"]["input"], options=options):
        if isinstance(message, SystemMessage) and message.subtype == "init":
            version = message.data.get("claude_code_version")
        elif isinstance(message, AssistantMessage):
            models.add(message.model)
            messages.append({"role": "assistant", "content": _blocks(message.content)})
        elif isinstance(message, UserMessage):
            messages.append({"role": "user", "content": _blocks(message.content)})
        elif isinstance(message, ResultMessage):
            result = message
    if result is None or result.is_error or result.subtype != "success":
        shown = (result.result or result.subtype) if result is not None else "no result"
        raise RuntimeError(f"the SDK did not complete the turn: {str(shown)[:300]}")
    usage = {key: value for key, value in (result.usage or {}).items() if key in USAGE_KEYS}
    usage["model_requests"] = result.num_turns
    if result.total_cost_usd is not None:
        usage["cost_usd"] = result.total_cost_usd
    also = sorted(set(result.model_usage or {}) - models)
    return {
        "schema": RESULT_SCHEMA,
        "text": result.result or "",
        "usage": usage,
        "served": {"models": sorted(models), "also_used": also,
                   "program": f"claude-agent-sdk {_sdk_version()}; claude {version}" if version else None,
                   "effort": effort},
        "messages": messages,
    }


def _sdk_version() -> str:
    from claude_agent_sdk import __version__

    return __version__


def main() -> int:
    parser = argparse.ArgumentParser(description="The Claude Agent SDK as a harness for pale-run (exec:).")
    parser.add_argument("--model", required=True, help="the Claude model, e.g. claude-sonnet-5-5")
    parser.add_argument("--effort", choices=EFFORTS, help="the reasoning effort; default: the model's own")
    parser.add_argument("--program", help="a Claude Code program to use in place of the one the SDK bundles")
    args = parser.parse_args()
    turn = json.loads(sys.stdin.read())
    try:
        result = asyncio.run(take_turn(turn, args.model, args.effort, args.program))
    except Exception as exc:  # noqa: BLE001
        # Any failure is the harness's: the runner records it as a fault, not as the agent's answer.
        print(f"{exc.__class__.__name__}: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
