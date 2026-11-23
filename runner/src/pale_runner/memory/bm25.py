"""Okapi BM25, for retrieval by the words a text shares with the query.

The scoring is the standard one (Robertson and Zaragoza, "The Probabilistic
Relevance Framework: BM25 and Beyond", 2009), with k1 = 1.2 and b = 0.75 and
the non-negative idf log(1 + (N - n + 0.5) / (n + 0.5)). Words are runs of
letters and digits, lower case; nothing is stemmed and no word is dropped.

It needs no model, which is why it is here: it is the classic sparse
baseline, and where no embedding provider is available it is the retriever
that can be named in its place, as such (`retriever=bm25`).
"""

from __future__ import annotations

import math
import re
from collections import Counter
from typing import List, Sequence

K1, B = 1.2, 0.75
_WORD = re.compile(r"[^\W_]+", re.UNICODE)


def words(text: str) -> List[str]:
    return [word.lower() for word in _WORD.findall(text)]


class BM25:
    def __init__(self, texts: Sequence[str] = ()) -> None:
        self._docs: List[Counter] = []
        self._lengths: List[int] = []
        self._df: Counter = Counter()
        for text in texts:
            self.add(text)

    def add(self, text: str) -> None:
        counts = Counter(words(text))
        self._docs.append(counts)
        self._lengths.append(sum(counts.values()))
        self._df.update(counts.keys())

    def scores(self, query: str) -> List[float]:
        """One score per text, in the order added; 0 for a text sharing no word with the query."""
        n = len(self._docs)
        if not n:
            return []
        average = sum(self._lengths) / n or 1.0
        terms = set(words(query))
        out = []
        for counts, length in zip(self._docs, self._lengths):
            score = 0.0
            for term in terms:
                tf = counts.get(term, 0)
                if not tf:
                    continue
                idf = math.log(1 + (n - self._df[term] + 0.5) / (self._df[term] + 0.5))
                score += idf * tf * (K1 + 1) / (tf + K1 * (1 - B + B * length / average))
            out.append(score)
        return out
