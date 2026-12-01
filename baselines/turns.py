"""What a baseline that wraps a whole agent does with a turn of the runner
(docs/agent-interface.md): read it, say it to the agent, write the result.
Standard library only, so that it runs in any agent's own environment.

A whole agent is a program with a loop, tools and often a memory of its own.
The baselines built on one (nanobot/, hermes-agent/) keep three rules:

- The task's tools are the agent's only way to act: they are given to it as
  the MCP server the runner names. Its own tools that reach beyond the task
  (a shell, the web) or that need a service of its own that is not running
  here (schedules, channels) are turned off. Those its memory is made of stay.
- With `--memory own` the agent remembers by itself: it keeps the
  conversation, is told only what is new in each turn, and tidies its memory
  when the runner says a conversation has ended. Everything it keeps is in
  the folder PALE_AGENT_STATE, which the runner puts in the record.
- With any other memory the agent keeps nothing: each turn it starts empty
  and is given the runner's reference prompt whole, so that runs differ from
  the runner's own agents in the agent's loop and nothing else.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

RESULT_SCHEMA = "pale.turn-result/0.1"
AFTER_SESSION = "after_session"
OWN = "own"
_OWN_ROLES = ("assistant", "note", "tool_call", "tool_result", "memory")  # what the agent itself put in a conversation


def read_turn() -> Dict[str, Any]:
    return json.loads(sys.stdin.read())


def server(turn: Dict[str, Any]) -> Dict[str, Any]:
    """The runner's MCP server for this turn: {"command", "args", "env"}."""
    with open(os.environ["PALE_MCP_CONFIG"], encoding="utf-8") as handle:
        return json.load(handle)["mcpServers"][turn["mcp_server"]]


def home(turn: Dict[str, Any], name: str) -> Path:
    """Where the agent keeps its files: in the run's folder with `--memory
    own`, and otherwise in this turn's own folder, which is gone after it."""
    base = Path(os.environ["PALE_AGENT_STATE"]) if turn.get("memory") == OWN else Path.cwd()
    folder = base / name
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def lines(items: List[Dict[str, Any]], owner: str) -> List[str]:
    """What others put in a conversation, worded as the runner words it for its own agents."""
    out = []
    for item in items:
        role, text = item.get("role"), item.get("text", "")
        if role == "user":
            out.append(f"{owner}: {text}")
        elif role == "no_reply":
            out.append(f"({owner} did not reply)")
        elif role in ("event", "hint"):
            out.append(f"{role}: {text}")
        elif role == "assistant":
            out.append(f"you: {text}")
    return out


def new_items(turn: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The entries that came after the agent's own last one."""
    items = turn["items"]
    last = max((index for index, item in enumerate(items) if item.get("role") in _OWN_ROLES), default=-1)
    return items[last + 1:]


def message(turn: Dict[str, Any]) -> str:
    """What to say to the agent in this turn. An agent that keeps the
    conversation is told the time, which may have moved since its last turn
    (the person took a while to answer), and what is new; at the start of a
    conversation also what the runner tells every agent about a turn and its
    tools. An agent that keeps nothing is given the reference prompt whole."""
    prompt = turn["prompt"]
    if turn.get("memory") != OWN:
        return prompt["system"] + "\n\n" + prompt["input"]
    new = "\n".join(lines(new_items(turn), turn["owner"]))
    started = any(item.get("role") in _OWN_ROLES for item in turn["items"])
    told = f"It is now {turn['now']}.\n\n{new}"
    return told if started else f"{prompt['system']}\n\n{told}"


def transcript(turn: Dict[str, Any]) -> str:
    """A conversation that has ended, as text: for one the agent did not keep itself."""
    return "\n".join([f"[A conversation with {turn['owner']} on {turn['now']}]", *lines(turn["items"], turn["owner"])])


def write_result(text: str, usage: Optional[Dict[str, Any]] = None, models: Optional[List[str]] = None,
                 program: str = "") -> None:
    """The turn's result, as the last line of the output."""
    result: Dict[str, Any] = {"schema": RESULT_SCHEMA, "text": text}
    if usage:
        result["usage"] = usage
    if models or program:
        result["served"] = {**({"models": models} if models else {}), **({"program": program} if program else {})}
    sys.stdout.write("\n" + json.dumps(result, ensure_ascii=False) + "\n")
    sys.stdout.flush()
