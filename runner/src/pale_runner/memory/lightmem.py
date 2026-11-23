"""LightMem (Fang et al., 2025, arXiv 2510.18866, "LightMem: Lightweight and
Efficient Memory-Augmented Generation"), as zjunlp/LightMem has it at commit
80211869 (2026-11-17; MIT), WITHOUT ITS SENSORY MODULE. Its prompts are in
prompts_lightmem.py, verbatim.

Which variant, and why. The sensory module (pre-compression with LLMLingua-2
and topic segmentation, which needs the same BERT model's attentions) runs a
local model that cannot be used here. The code's own defaults switch both off
(`pre_compress=False`, `topic_segment=False`), and without the compressor the
segmenter cannot run at all; that path is what is implemented. The paper
ablates topic segmentation (-6.3 points of accuracy with GPT on LongMemEval),
so results from this memory are those of "LightMem without the sensory
module", and are reported as such (`settings`).

Writing, once per finished conversation:
1. Short-term memory: the conversation is one segment (no segmentation),
   flushed at its end (`force_extract`), so that the next conversation can use
   it. One call extracts facts: system METADATA_GENERATE_PROMPT, user
   "--- Topic 1 ---" and one line per message, "[<time>, <weekday>]
   <n//2>.<role>: <text>", with the code's numbering and its times (the
   conversation's start plus 500 ms per message). By default only the
   person's messages are given (`messages_use="user_only"`, the paper's
   setting); `messages=hybrid` gives the agent's replies too. Tool calls are
   not messages and are not given. Reply {"data": [{"source_id", "fact"}]};
   each fact is a long-term entry, with its source message's time.
2. Sleep-time update, between conversations (the code runs it as two
   explicit calls "after construction"; here after each conversation, the
   time between them being when it can happen): for every entry, the 20 most
   similar earlier-or-same-time entries are found and the 10 best kept
   (`construct_update_queue_all_entries`); then every entry that is in another
   entry's queue with a similarity of at least `threshold` (0.9, the code's
   default) gets one call (UPDATE_PROMPT, user "Target memory:...\\nCandidate
   memories:\\n- ..."), which updates its text, deletes it or ignores it
   (`offline_update_all_entries`). All of these calls see the entries as they
   were when the step began, as the code's do. An updated entry keeps its old
   vector, as in the code. The threshold is on
   cosine similarity, so with BM25 in place of embeddings this step cannot
   run and does not (`settings` says so).

Reading (`retrieve`): the `k` entries (default 10, the function's default)
most similar to the query, each shown as "<time> <weekday> <fact>".
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from pale_user.llm import LLM
from pale_user.schema import parse_time

from pale_runner.memory import LIGHTMEM, known_options, option_int
from pale_runner.memory.embeddings import Embedder
from pale_runner.memory.prompts_lightmem import METADATA_GENERATE_PROMPT, UPDATE_PROMPT
from pale_runner.memory.retrieval import EMBEDDINGS
from pale_runner.memory.units import query_of
from pale_runner.memory.written import WrittenMemory, notes_shown, said_lines

QUEUE_TOP_K, QUEUE_KEEP = 20, 10  # construct_update_queue_all_entries defaults
OFFSET_MS = 500  # assign_sequence_numbers_with_timestamps

FACTS_SCHEMA = {"type": "object", "properties": {"data": {"type": "array", "items": {
    "type": "object", "properties": {"source_id": {"type": "integer"}, "fact": {"type": "string"}},
    "required": ["source_id", "fact"], "additionalProperties": False}}}, "required": ["data"],
    "additionalProperties": False}
UPDATE_SCHEMA = {"type": "object", "properties": {
    "action": {"type": "string", "enum": ["update", "delete", "ignore"]}, "new_memory": {"type": "string"}},
    "required": ["action"], "additionalProperties": False}


def _time(at: str, position: int) -> datetime:
    start = parse_time(at)  # as tasks write it, a trailing Z included
    if start is None:
        raise ValueError(f"lightmem: cannot read the conversation's time {at!r}")
    return start + timedelta(milliseconds=OFFSET_MS * position)


class LightMem(WrittenMemory):
    name = LIGHTMEM

    def __init__(self, options: Dict[str, str], llm: LLM, embedder: Optional[Embedder]) -> None:
        super().__init__(llm, embedder)
        known_options(options, ("k", "messages", "threshold", "retriever"), LIGHTMEM)
        self.k = option_int(options, "k", 10)
        self.messages = options.get("messages", "user_only")
        if self.messages not in ("user_only", "hybrid"):
            raise ValueError("lightmem: messages= is user_only or hybrid")
        try:
            self.threshold = float(options.get("threshold", "0.9"))
        except ValueError:
            raise ValueError("lightmem: threshold= is a number") from None
        self.entries: Dict[str, Dict[str, Any]] = {}  # id -> {"memory", "time", "queue"}
        self.topic = 0

    def settings(self) -> Dict[str, Any]:
        return {"k": self.k, "messages": self.messages, "threshold": self.threshold, "retriever": self.index.kind,
                "variant": "without the sensory module (no pre-compression, no topic segmentation)",
                "sleep_time_update": "on" if self.index.kind == EMBEDDINGS else "off: its threshold is on cosine "
                                                                              "similarity, which BM25 does not give",
                "code": "zjunlp/LightMem 80211869"}

    def remember(self, session: Dict[str, Any]) -> None:
        said = said_lines(session, session.get("owner", "the person"))
        if not said:
            return
        allowed = {"user"} if self.messages == "user_only" else {"user", "assistant"}
        self.topic += 1
        lines = []
        for position, line in enumerate(said):
            if line["role"] in allowed:
                when = _time(session["at"], position)
                stamp = when.strftime("%Y-%m-%dT%H:%M:%S.") + f"{when.microsecond // 1000:03d}"
                lines.append(f"[{stamp}, {when.strftime('%a')}] {position // 2}.{line['role']}: {line['text']}")
        if not lines:
            return
        got = self.ask("extract facts", METADATA_GENERATE_PROMPT, f"--- Topic {self.topic} ---\n" + "\n".join(lines),
                       FACTS_SCHEMA)
        added = []
        for fact in (got or {}).get("data", []):
            if not fact["fact"].strip():
                continue
            source = min(max(fact["source_id"] * 2, 0), len(said) - 1)  # the code maps source_id back as sid * 2
            key = str(uuid.uuid4())
            self.entries[key] = {"memory": fact["fact"], "time": _time(session["at"], source), "queue": []}
            added.append((key, fact["fact"]))
        if added:
            self.index.put_many(added)
        self.note(event="extracted", facts=[text for _, text in added])
        if self.index.kind == EMBEDDINGS:
            self._sleep_time_update()

    def _sleep_time_update(self) -> None:
        for key, entry in self.entries.items():
            # By the stored vectors, as the code searches with each entry's own vector.
            earlier = [(other, score) for other, score in self.index.similar_to(key)
                       if self.entries[other]["time"] <= entry["time"]][:QUEUE_TOP_K]
            entry["queue"] = sorted(earlier, key=lambda pair: -pair[1])[:QUEUE_KEEP]
        # The code takes every entry's text and queue once (`get_all`) and decides on all of them from that:
        # an entry deleted or rewritten meanwhile is still a candidate for the others, as it was.
        before = {key: (entry["memory"], list(entry["queue"])) for key, entry in self.entries.items()}
        for key, (text, _) in before.items():
            sources = [other for other, (_, queue) in before.items()
                       if any(target == key and score >= self.threshold for target, score in queue)]
            if not sources:
                continue
            user = (f"Target memory:{text}\n"
                    "Candidate memories:\n" + "\n".join(f"- {before[s][0]}" for s in sources))
            decided = self.ask("sleep-time update", UPDATE_PROMPT, user, UPDATE_SCHEMA) or {"action": "ignore"}
            if decided["action"] == "delete":
                self.note(event="delete", memory=self.entries.pop(key)["memory"])
                self.index.remove(key)
            elif decided["action"] == "update" and decided.get("new_memory"):
                self.note(event="update", old=self.entries[key]["memory"], new=decided["new_memory"])
                self.entries[key]["memory"] = decided["new_memory"]  # the old vector is kept, as in the code

    def recall(self, now: Dict[str, Any]) -> List[Dict[str, Any]]:
        query = query_of(now, now.get("owner", "the person"))
        found = [key for key, _ in self.index.search(query, self.k)] if query else []
        shown = []
        for key in found:
            when = self.entries[key]["time"]
            stamp = when.strftime("%Y-%m-%dT%H:%M:%S.") + f"{when.microsecond // 1000:03d}"
            shown.append(f"{stamp} {when.strftime('%a')} {self.entries[key]['memory']}")
        self.last = {"entries": len(self.entries), "shown": len(shown), "retriever": self.index.kind}
        self.note(event="recall", query=query, found=found)
        latest = max((self.entries[key]["time"].isoformat() for key in found), default=now.get("at", ""))
        return notes_shown(shown, latest)
