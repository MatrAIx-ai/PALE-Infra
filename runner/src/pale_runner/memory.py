"""What the agent under test keeps from one session to the next.

The agent under test is a model with a memory. The model itself keeps
nothing: in every turn it is shown what its memory gives it. The runner hands
the memory the whole record of each session when the session ends, as the
agent saw it, and before every turn asks it what to show. Which memory was
used is written to `run.json`, since it changes what an agent can do.

A memory has two methods:

    remember(session)   a session has ended; `session` is
                        {"session", "at", "items", "messages"}
    recall(now)         what to show in this turn: a list of
                        {"session", "at", "items"}, oldest first. `now` is
                        {"session", "at", "items"} of the session in progress,
                        for memories that choose by what is being talked about.

Items are the entries of a conversation as `conversation.jsonl` holds them
(`user`, `assistant`, `tool_call`, `tool_result`, `note`, ...). A memory that
writes its own notes returns them as items with the role `memory` and a
`text`.

Three are built in. A memory system from elsewhere (one that writes, links
and retrieves its own notes, for instance) implements the same two methods.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

FULL = "full"
TRANSCRIPTS = "transcripts"
NONE = "none"

OMITTED = "(left out of your memory: it no longer fits)"


class Memory:
    name = "memory"
    # What the last `recall` did that a reader of the record should know,
    # such as how much was left out. Written to `turns.jsonl`.
    last: Optional[Dict[str, Any]] = None

    def remember(self, session: Dict[str, Any]) -> None:
        raise NotImplementedError

    def recall(self, now: Dict[str, Any]) -> List[Dict[str, Any]]:
        raise NotImplementedError


class NoMemory(Memory):
    """Every session starts from nothing. What was done before is found only in the Apps."""

    name = NONE

    def remember(self, session: Dict[str, Any]) -> None:
        pass

    def recall(self, now: Dict[str, Any]) -> List[Dict[str, Any]]:
        return []


class Transcripts(Memory):
    """What the agent and the user said to each other, as a chat history keeps
    it. Not the agent's tool calls, their results or its own notes."""

    name = TRANSCRIPTS

    def __init__(self) -> None:
        self._sessions: List[Dict[str, Any]] = []

    def remember(self, session: Dict[str, Any]) -> None:
        items = [{"role": "user" if m["role"] == "user" else "assistant", "text": m["text"]}
                 for m in session["messages"]]
        self._sessions.append({"session": session["session"], "at": session["at"], "items": items})

    def recall(self, now: Dict[str, Any]) -> List[Dict[str, Any]]:
        return list(self._sessions)


class FullContext(Memory):
    """Everything of the earlier sessions as the agent saw it: what was said,
    every tool call with its result, its own notes.

    `limit` bounds the size of what is shown, in characters of the recorded
    items. Beyond it, tool results are replaced by a one-line marker, the
    oldest first; what was said and which tools were called is always kept.
    How many results were left out is reported in `last`, so the record shows
    when the memory was not whole.
    """

    name = FULL

    def __init__(self, limit: int = 400_000) -> None:
        self.limit = limit
        self._sessions: List[Dict[str, Any]] = []

    def remember(self, session: Dict[str, Any]) -> None:
        self._sessions.append({"session": session["session"], "at": session["at"],
                               "items": [dict(item) for item in session["items"]]})

    def recall(self, now: Dict[str, Any]) -> List[Dict[str, Any]]:
        def size(item: Dict[str, Any]) -> int:
            return len(json.dumps({k: item[k] for k in ("text", "arguments", "result") if k in item}, ensure_ascii=False))

        shown = [{**session, "items": list(session["items"])} for session in self._sessions]
        total = sum(size(item) for session in shown for item in session["items"])
        omitted = 0
        for session in shown:
            for index, item in enumerate(session["items"]):
                if total <= self.limit:
                    break
                if item.get("role") == "tool_result" and item.get("result", {}).get("status") != "left_out":
                    short = {**item, "result": {"status": "left_out", "message": OMITTED}}
                    total -= size(item) - size(short)
                    session["items"][index] = short
                    omitted += 1
        self.last = {"sessions": len(shown), "characters": total, "results_left_out": omitted}
        return shown


def make_memory(name: str) -> Memory:
    kinds = {FULL: FullContext, TRANSCRIPTS: Transcripts, NONE: NoMemory}
    if name not in kinds:
        raise ValueError(f"unknown memory: {name!r} (known: {', '.join(kinds)})")
    return kinds[name]()
