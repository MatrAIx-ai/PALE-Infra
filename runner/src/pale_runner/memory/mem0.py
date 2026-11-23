"""Mem0 (Chhikara et al., 2025, arXiv 2504.19413), its base, non-graph memory,
as the open-source code had it at v0.1.95 (mem0ai/mem0, commit ad98f542f8c2,
2025-04-30, two days after the paper; Apache-2.0). Its prompts are in
prompts_mem0.py, verbatim.

Why that version: the paper's numbers came from Mem0's hosted platform, not
from the open-source code; the open-source code never had the paper's
conversation summary or window of recent messages; and from v2.0.0
(2026-04-16) it no longer updates or deletes memories at all. v0.1.95 is the
open-source code of the paper's time, with the four operations the paper
describes.

Writing (`Memory.add` -> `_add_to_vector_store`), once per finished
conversation:
1. What was said is formatted as "user: ...\\nassistant: ...\\n"
   (`parse_messages`); tool calls and results are not in it, as Mem0 drops
   every role but system, user and assistant.
2. One call extracts facts: system FACT_RETRIEVAL_PROMPT, user
   "Input:\\n" + the conversation; reply {"facts": [...]}.
3. Each fact retrieves the 5 most similar existing memories; the hits of all
   facts are pooled and de-duplicated, and their ids replaced by "0", "1", ...
4. One call decides for all facts at once: the update prompt
   (`get_update_memory_messages`) with the pooled memories and the facts;
   reply {"memory": [{"id", "text", "event", "old_memory"}]}.
5. ADD makes a new memory, UPDATE replaces a memory's text (and its vector),
   DELETE removes it, NONE does nothing. An id the call made up is skipped.

Reading (`search`): the query is embedded and the `k` most similar memories
are returned, shown as "<time>: <memory>", the form of the paper's evaluation
scripts. The search limit of the code is 100; the paper's evaluation searched
30, which is the default here (`k`).

Adapted, and why:
- "Today's date" in the fact prompt was the machine's date at import; here it
  is the simulated date of the conversation being written.
- A memory's time is the conversation's (the paper's evaluation passed it as
  metadata), not the machine's.
- Messages go in per conversation (one add per conversation, as the code takes
  whatever it is given). `batch=N` adds them N at a time instead, as the
  paper's evaluation did with N = 2.
- The calls go to the memory's model with a JSON schema in place of OpenAI's
  JSON mode; the code's sampling settings (temperature 0.1, top_p 0.1) cannot
  be set through every provider here and are not.
"""

from __future__ import annotations

import uuid
from typing import Any, Dict, List, Optional

from pale_user.llm import LLM

from pale_runner.memory import MEM0, known_options, option_int
from pale_runner.memory.embeddings import Embedder
from pale_runner.memory.prompts_mem0 import fact_retrieval_prompt, get_update_memory_messages
from pale_runner.memory.units import query_of
from pale_runner.memory.written import WrittenMemory, notes_shown, said_lines

PER_FACT = 5  # existing memories retrieved for each new fact (v0.1.95 `_add_to_vector_store`)

FACTS_SCHEMA = {"type": "object", "properties": {"facts": {"type": "array", "items": {"type": "string"}}},
                "required": ["facts"], "additionalProperties": False}
UPDATE_SCHEMA = {
    "type": "object",
    "properties": {"memory": {"type": "array", "items": {
        "type": "object",
        "properties": {"id": {"type": "string"}, "text": {"type": "string"},
                       "event": {"type": "string", "enum": ["ADD", "UPDATE", "DELETE", "NONE"]},
                       "old_memory": {"type": "string"}},
        "required": ["id", "text", "event"], "additionalProperties": False}}},
    "required": ["memory"], "additionalProperties": False,
}


def parse_messages(lines: List[Dict[str, str]]) -> str:
    """As mem0/memory/utils.py `parse_messages`, for user and assistant."""
    return "".join(f"{line['role']}: {line['text']}\n" for line in lines)


class Mem0(WrittenMemory):
    name = MEM0

    def __init__(self, options: Dict[str, str], llm: LLM, embedder: Optional[Embedder]) -> None:
        super().__init__(llm, embedder)
        known_options(options, ("k", "batch", "retriever"), MEM0)
        self.k = option_int(options, "k", 30)
        self.batch = option_int(options, "batch", 0, least=0)
        self.memories: Dict[str, Dict[str, Any]] = {}  # id -> {"text", "created_at", "updated_at"}

    def settings(self) -> Dict[str, Any]:
        return {"k": self.k, "batch": self.batch or "conversation", "retriever": self.index.kind,
                "code": "mem0ai/mem0 v0.1.95"}

    def remember(self, session: Dict[str, Any]) -> None:
        lines = said_lines(session, session.get("owner", "the person"))
        size = self.batch or len(lines) or 1
        for start in range(0, len(lines), size):
            self._add(lines[start:start + size], session["at"])

    def _add(self, lines: List[Dict[str, str]], at: str) -> None:
        if not lines:
            return
        got = self.ask("extract facts", fact_retrieval_prompt(at[:10]), "Input:\n" + parse_messages(lines),
                       FACTS_SCHEMA)
        facts = [fact for fact in (got or {}).get("facts", []) if isinstance(fact, str) and fact.strip()]
        pooled: Dict[str, str] = {}
        for fact in facts:
            for key, _ in self.index.search(fact, PER_FACT):
                pooled.setdefault(key, self.memories[key]["text"])
        temp = {str(position): key for position, key in enumerate(pooled)}
        old = [{"id": str(position), "text": text} for position, text in enumerate(pooled.values())]
        # v0.1.95 sends the update prompt as the only, user, message.
        decided = self.ask("update memories", "", get_update_memory_messages(old, facts), UPDATE_SCHEMA)
        for entry in (decided or {}).get("memory", []):
            text, event = entry.get("text", ""), entry.get("event")
            if not text:  # the code skips an entry without text, whatever its event
                continue
            if event == "ADD":
                key = str(uuid.uuid4())
                self.memories[key] = {"text": text, "created_at": at, "updated_at": None}
                self.index.put(key, text)
            elif event in ("UPDATE", "DELETE"):
                key = temp.get(entry.get("id"))
                if key is None or key not in self.memories:
                    # The code's lookup or its vector store fails on it, and it logs that and goes on.
                    reason = "an id that was not among the memories shown" if key is None else "a memory already deleted"
                    self.note(event="skipped", reason=reason, entry=entry)
                    continue
                if event == "UPDATE":
                    self.memories[key].update(text=text, updated_at=at)
                    self.index.put(key, text)
                else:
                    self.memories.pop(key)
                    self.index.remove(key)
            self.note(event=event, id=entry.get("id"), text=text)

    def recall(self, now: Dict[str, Any]) -> List[Dict[str, Any]]:
        query = query_of(now, now.get("owner", "the person"))
        found = self.index.search(query, self.k) if query else []
        shown = [f"{self.memories[key]['created_at']}: {self.memories[key]['text']}" for key, _ in found]
        self.last = {"memories": len(self.memories), "shown": len(shown), "retriever": self.index.kind}
        self.note(event="recall", query=query, found=[{"id": key, "score": round(score, 4)} for key, score in found])
        latest = max((self.memories[key]["updated_at"] or self.memories[key]["created_at"] for key, _ in found),
                     default=now.get("at", ""))
        return notes_shown(shown, latest)
