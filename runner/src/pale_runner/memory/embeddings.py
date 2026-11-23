"""Text embeddings, from a provider named as `provider:model`.

    voyage:<model>              Voyage AI, the provider Anthropic's documentation    VOYAGE_API_KEY
                                recommends (Anthropic has no embedding model of
                                its own). e.g. voyage-4, voyage-4-lite
    openai:<model>              OpenAI. e.g. text-embedding-3-small                  OPENAI_API_KEY
    openai-compatible:<model>   a server that speaks OpenAI's embeddings request     PALE_EMBED_BASE_URL
                                (a self-hosted open model, for instance)              (PALE_EMBED_API_KEY)

Keys come from the environment only. PALE_EMBED_BASE_URL also overrides the
address of the first two (Voyage keys issued through MongoDB Atlas are used at
https://ai.mongodb.com/v1).

Request formats, as the providers document them (read 2026-11-23):
- Voyage: POST <base>/embeddings, {"input": [...], "model", "input_type":
  "query"|"document"}; reply {"data": [{"embedding", "index"}], "usage":
  {"total_tokens"}}; at most 1,000 texts per request.
- OpenAI: POST <base>/embeddings, {"input": [...], "model"}; reply {"data":
  [{"embedding", "index"}], "usage": {"prompt_tokens", "total_tokens"}}; at most
  2,048 texts per request, none empty.

Vectors are cached by text for the length of a run, so a text is embedded once.
"""

from __future__ import annotations

import math
import os
import time
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence

from pale_user.llm import LLMError, _address, _key, post_json
from pale_user.served import Served

VOYAGE, OPENAI, COMPATIBLE = "voyage", "openai", "openai-compatible"
PROVIDERS = (VOYAGE, OPENAI, COMPATIBLE)
_DEFAULT_URL = {VOYAGE: "https://api.voyageai.com/v1", OPENAI: "https://api.openai.com/v1"}
_KEY = {VOYAGE: "VOYAGE_API_KEY", OPENAI: "OPENAI_API_KEY", COMPATIBLE: "PALE_EMBED_API_KEY"}
_BATCH = {VOYAGE: 128, OPENAI: 256, COMPATIBLE: 64}
QUERY, DOCUMENT = "query", "document"


class Embedder:
    """Turns texts into vectors. `kind` says what the texts are (QUERY or
    DOCUMENT); a provider that does not distinguish ignores it."""

    name = "embedder"

    def __init__(self) -> None:
        self.served = Served()
        self.usage: Dict[str, int] = {"texts": 0, "tokens": 0}
        self._cache: Dict[tuple, List[float]] = {}

    def embed(self, texts: Sequence[str], kind: str = DOCUMENT) -> List[List[float]]:
        missing = [text for text in dict.fromkeys(texts) if (kind, text) not in self._cache]
        if missing:
            for text, vector in zip(missing, self._embed(missing, kind)):
                self._cache[(kind, text)] = vector
        return [self._cache[(kind, text)] for text in texts]

    def _embed(self, texts: List[str], kind: str) -> List[List[float]]:
        raise NotImplementedError


class HttpEmbedder(Embedder):
    def __init__(self, provider: str, model: str, url: str, key: Optional[str], timeout_s: float = 60.0,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        super().__init__()
        self.provider, self.model, self.url, self.key = provider, model, url.rstrip("/") + "/embeddings", key
        self.timeout_s, self._sleep = timeout_s, sleep
        self.name = f"{provider}:{model}"

    def _embed(self, texts: List[str], kind: str) -> List[List[float]]:
        out: List[List[float]] = []
        size = _BATCH[self.provider]
        for start in range(0, len(texts), size):
            batch = [text if text.strip() else " " for text in texts[start:start + size]]
            body: Dict[str, Any] = {"input": batch, "model": self.model}
            if self.provider == VOYAGE:
                body["input_type"] = kind
            headers = {"Authorization": f"Bearer {self.key}"} if self.key else {}
            reply = post_json(self.url, headers, body, self.timeout_s, self._sleep, self.key)
            data = reply.get("data")
            if not isinstance(data, list) or len(data) != len(batch):
                raise LLMError(f"the embedding API returned {len(data) if isinstance(data, list) else 'no'} "
                               f"vectors for {len(batch)} texts")
            ordered = sorted(data, key=lambda row: row.get("index", 0) if isinstance(row, dict) else 0)
            for row in ordered:
                vector = row.get("embedding") if isinstance(row, dict) else None
                if not isinstance(vector, list) or not vector:
                    raise LLMError("the embedding API returned an entry without a vector")
                out.append([float(value) for value in vector])
            self.served.saw(model=reply.get("model") if isinstance(reply.get("model"), str) else None)
            usage = reply.get("usage") if isinstance(reply.get("usage"), dict) else {}
            self.usage["texts"] += len(batch)
            self.usage["tokens"] += int(usage.get("total_tokens") or 0)
        return out


def make_embedder(spec: str, env: Optional[Mapping[str, str]] = None) -> Embedder:
    env = os.environ if env is None else env
    provider, _, model = spec.partition(":")
    if provider not in PROVIDERS or not model:
        raise LLMError(f"an embedder is named as provider:model, with provider one of {', '.join(PROVIDERS)}; "
                       f"got {spec!r}")
    base = env.get("PALE_EMBED_BASE_URL") or _DEFAULT_URL.get(provider)
    if not base:
        raise LLMError("openai-compatible embeddings need PALE_EMBED_BASE_URL")
    key = _key(env.get(_KEY[provider], ""), _KEY[provider])
    if provider in (VOYAGE, OPENAI) and not key:
        raise LLMError(f"{provider} embeddings need {_KEY[provider]} in the environment")
    return HttpEmbedder(provider, model, _address(base, "PALE_EMBED_BASE_URL"), key)


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    norm = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return dot / norm if norm else 0.0
