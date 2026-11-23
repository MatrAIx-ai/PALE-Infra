"""An index of texts by id, searched by a query: with an embedding model
(cosine similarity of the vectors) or with BM25 (the words they share).

Memories that keep notes and change them (Mem0's updates, A-Mem's evolution)
need to replace and remove entries, so the index is keyed by id.
"""

from __future__ import annotations

from typing import Dict, List, Optional, Tuple

from pale_runner.memory.bm25 import BM25
from pale_runner.memory.embeddings import DOCUMENT, QUERY, Embedder, cosine

EMBEDDINGS, LEXICAL = "embeddings", "bm25"


class Index:
    kind = "index"

    def put_many(self, entries: List[Tuple[str, str]]) -> None:
        for key, text in entries:
            self.put(key, text)

    def put(self, key: str, text: str) -> None:
        raise NotImplementedError

    def remove(self, key: str) -> None:
        raise NotImplementedError

    def search(self, query: str, k: int) -> List[Tuple[str, float]]:
        """The `k` best entries for the query, best first, as (id, score).
        Entries with nothing in common with the query (score 0 under BM25) are
        not returned."""
        raise NotImplementedError

    def __len__(self) -> int:
        raise NotImplementedError


class EmbeddingIndex(Index):
    kind = EMBEDDINGS

    def __init__(self, embedder: Embedder) -> None:
        self.embedder = embedder
        self._vectors: Dict[str, List[float]] = {}

    def put(self, key: str, text: str) -> None:
        self._vectors[key] = self.embedder.embed([text], DOCUMENT)[0]

    def put_many(self, entries: List[Tuple[str, str]]) -> None:
        vectors = self.embedder.embed([text for _, text in entries], DOCUMENT)
        for (key, _), vector in zip(entries, vectors):
            self._vectors[key] = vector

    def remove(self, key: str) -> None:
        self._vectors.pop(key, None)

    def similar_to(self, key: str) -> List[Tuple[str, float]]:
        """Every other entry by the cosine similarity of its stored vector to
        this entry's stored vector, best first."""
        own = self._vectors[key]
        scored = [(other, cosine(own, vector)) for other, vector in self._vectors.items() if other != key]
        return sorted(scored, key=lambda pair: -pair[1])

    def search(self, query: str, k: int) -> List[Tuple[str, float]]:
        if not self._vectors or not query.strip() or k <= 0:
            return []
        wanted = self.embedder.embed([query], QUERY)[0]
        scored = [(key, cosine(wanted, vector)) for key, vector in self._vectors.items()]
        return sorted(scored, key=lambda pair: -pair[1])[:k]

    def __len__(self) -> int:
        return len(self._vectors)


class LexicalIndex(Index):
    kind = LEXICAL

    def __init__(self) -> None:
        self._texts: Dict[str, str] = {}
        self._built: Optional[Tuple[List[str], BM25]] = None

    def put(self, key: str, text: str) -> None:
        self._texts[key] = text
        self._built = None

    def put_many(self, entries: List[Tuple[str, str]]) -> None:
        for key, text in entries:
            self.put(key, text)

    def remove(self, key: str) -> None:
        if self._texts.pop(key, None) is not None:
            self._built = None

    def search(self, query: str, k: int) -> List[Tuple[str, float]]:
        if not self._texts or not query.strip() or k <= 0:
            return []
        if self._built is None:
            keys = list(self._texts)
            self._built = (keys, BM25([self._texts[key] for key in keys]))
        keys, bm25 = self._built
        scored = [(key, score) for key, score in zip(keys, bm25.scores(query)) if score > 0]
        return sorted(scored, key=lambda pair: -pair[1])[:k]

    def __len__(self) -> int:
        return len(self._texts)


def make_index(embedder: Optional[Embedder]) -> Index:
    return EmbeddingIndex(embedder) if embedder is not None else LexicalIndex()
