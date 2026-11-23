"""What the memories that write notes with a model share: the calls to that
model, their record, and their failures.

Each call to the memory's model is written to `memory.jsonl` with what it was
for and what came back. A call that fails is counted: the published systems
mostly go on without its result, and so do these, but a memory that lost part
of what it should have written is not the memory the run claims to have, so
the runner counts such a run as one with a fault (`run.json` `faults`).
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from pale_user.llm import LLM, LLMError, complete_json

from pale_runner.memory import Memory
from pale_runner.memory.embeddings import Embedder
from pale_runner.memory.retrieval import make_index


class WrittenMemory(Memory):
    """A memory that writes notes with `llm` and retrieves them through an
    index made with `embedder` (or BM25 when there is none, said so)."""

    def __init__(self, llm: LLM, embedder: Optional[Embedder]) -> None:
        self.llm = llm
        self.embedder = embedder
        self.index = make_index(embedder)
        self.calls = 0
        self.failures: List[str] = []

    def served(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {"model": {**self.llm.served.to_dict(), "calls": self.calls,
                                         "failed": len(self.failures)}}
        if self.embedder is not None:
            out["embedder"] = {**self.embedder.served.to_dict(), "usage": dict(self.embedder.usage)}
        return out

    def faults(self) -> List[str]:
        return [f"memory_model_error: {len(self.failures)} of {self.calls} calls failed"] if self.failures else []

    def ask(self, purpose: str, system: str, user: str, schema: Dict[str, Any]) -> Optional[Any]:
        """One structured call to the memory's model; None when it failed."""
        self.calls += 1
        try:
            value = complete_json(self.llm, system, user, schema)
        except LLMError as exc:
            self.failures.append(f"{purpose}: {exc}")
            self.note(event="model_call", purpose=purpose, error=f"{exc.__class__.__name__}: {exc}")
            return None
        self.note(event="model_call", purpose=purpose, output=value)
        return value


def said_lines(session: Dict[str, Any], owner: str) -> List[Dict[str, str]]:
    """What was said in a conversation, as (role, text) with role "user" or
    "assistant": the person's messages and the agent's chat replies. Tool calls,
    their results, notes and events are not in it."""
    out = []
    for message in session.get("messages") or []:
        role = "user" if message.get("role") == "user" else "assistant"
        if message.get("text"):
            out.append({"role": role, "text": message["text"]})
    if not session.get("messages"):
        # A conversation from before the task is given as items only.
        for item in session.get("items", []):
            if item.get("role") in ("user", "assistant") and item.get("text"):
                out.append({"role": item["role"], "text": item["text"]})
    return out


def notes_shown(notes: List[str], at: str) -> List[Dict[str, Any]]:
    """Notes as the agent is shown them: one entry of the role `memory` each,
    under one heading, the time of the latest of them."""
    return [{"session": "memory", "at": at, "items": [{"role": "memory", "text": text} for text in notes]}] if notes else []

