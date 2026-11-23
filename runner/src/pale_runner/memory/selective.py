"""Two memories that show the agent a part of what came before, unchanged.

- `fifo`: the most recent `k` units of the earlier conversations (default 20).
  What is older is gone, as from a buffer of fixed length.
- `rag`: the `k` units of the earlier conversations most like the
  conversation in progress (default 8), found by embeddings or, named as
  such, by BM25. The query is the last few things said in the conversation in
  progress; before anything is said, the k most recent units are shown.

Both work on units (units.py): a message, a note, an event, a tool call with
its result. What they show keeps the units' order and their conversations, so
it reads like the conversations it came from, with gaps.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from pale_runner.memory import FIFO, RAG, Memory, known_options, option_int
from pale_runner.memory.embeddings import Embedder
from pale_runner.memory.retrieval import make_index
from pale_runner.memory.units import Unit, query_of, shown, units_of


class _Units(Memory):
    def __init__(self) -> None:
        self._units: List[Unit] = []

    def remember(self, session: Dict[str, Any]) -> None:
        self._units.extend(units_of(session, session.get("owner", "the person")))


class Fifo(_Units):
    name = FIFO

    def __init__(self, options: Dict[str, str]) -> None:
        super().__init__()
        known_options(options, ("k",), FIFO)
        self.k = option_int(options, "k", 20)

    def settings(self) -> Dict[str, Any]:
        return {"k": self.k}

    def recall(self, now: Dict[str, Any]) -> List[Dict[str, Any]]:
        kept = self._units[-self.k:]
        self.last = {"units": len(self._units), "shown": len(kept)}
        return shown(kept)


class Rag(_Units):
    name = RAG

    def __init__(self, options: Dict[str, str], embedder: Optional[Embedder]) -> None:
        super().__init__()
        known_options(options, ("k", "retriever"), RAG)
        self.k = option_int(options, "k", 8)
        self.embedder = embedder
        self.index = make_index(embedder)
        self._by_key: Dict[str, Unit] = {}

    def settings(self) -> Dict[str, Any]:
        return {"k": self.k, "retriever": self.index.kind}

    def served(self) -> Dict[str, Any]:
        if self.embedder is None:
            return {}
        return {"embedder": {**self.embedder.served.to_dict(), "usage": dict(self.embedder.usage)}}

    def remember(self, session: Dict[str, Any]) -> None:
        added = units_of(session, session.get("owner", "the person"))
        self._units.extend(added)
        for unit in added:
            self._by_key[unit.key] = unit
        if added:
            self.index.put_many([(unit.key, unit.text) for unit in added])

    def recall(self, now: Dict[str, Any]) -> List[Dict[str, Any]]:
        query = query_of(now, now.get("owner", "the person"))
        if not query:
            kept, found = self._units[-self.k:], []
        else:
            found = self.index.search(query, self.k)
            kept = [self._by_key[key] for key, _ in found]
        self.last = {"units": len(self._units), "shown": len(kept), "retriever": self.index.kind}
        self.note(event="recall", query=query, found=[{"unit": key, "score": round(score, 4)} for key, score in found])
        return shown(kept)
