"""A-Mem (Xu et al., 2025, arXiv 2502.12110, "A-MEM: Agentic Memory for LLM
Agents"), as the code that reproduces the paper has it: WujiangXu/AgenticMemory,
commit f9a173de, memory_layer.py and test_advanced.py (MIT). Its prompts are in
prompts_amem.py, verbatim.

Writing, one note per unit of a finished conversation (`add_note`):
1. Note construction (`MemoryNote.analyze_content`): one call on the note's
   content gives keywords, a one-sentence context and tags. A failed call
   leaves [], "General", [].
2. The 5 notes most like the new note's content are found
   (`find_related_memories(note.content, k=5)`) and shown to one call
   (`evolution_system_prompt`), which decides whether the memory evolves:
   "strengthen" links the new note to neighbours it names (only those shown
   count) and may replace its tags; "update_neighbor" replaces the context
   and tags of the neighbours, in order, where the new value is not empty.
   Neighbours' keywords and content never change. The call is made even when
   there is no neighbour yet, as in this code.
3. The note is stored and its document ("content:... context:... keywords:
   ... tags: ...", `note_document`) indexed. Updated neighbours keep their
   old vector (as here by default; `refresh=1` re-indexes them). Every 100th
   note that evolved, the whole index is rebuilt with the consolidation
   document (content , context keywords tags).

Reading (`find_related_memories_raw`, and the paper's section 3.4): the `k`
notes (default 10, the paper's) most like the query, each followed by the
notes it links to (up to k + 1 of them, as the code's loop runs), shown in
the code's format. By default the query is the conversation's last few
things said, embedded as they are (the paper). With `query=keywords` a call
first turns them into keywords (`generate_query_llm` of the code's LoCoMo
runner, a step the paper does not describe).

Adapted, and why:
- A note's content is one unit of the conversation ("<name>: <text>",
  "assistant: <text>"), as the paper's runner made one note per turn of
  dialogue. By default only what was said becomes notes (`units=said`);
  `units=all` adds the agent's tool calls with their results and its notes.
- A note's time is the time of its entry in the conversation.
- The neighbours are named by their place in the order of insertion, as in
  this code; a link is to such a place.
- The code's sampling setting (temperature 0.7) is not set.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from pale_user.llm import LLM

from pale_runner.memory import AMEM, known_options, option_int
from pale_runner.memory.embeddings import Embedder
from pale_runner.memory.prompts_amem import ANALYZE_PROMPT, EVOLUTION_PROMPT, SYSTEM, query_keywords_prompt
from pale_runner.memory.retrieval import make_index
from pale_runner.memory.units import SAID, query_of, units_of
from pale_runner.memory.written import WrittenMemory, notes_shown

NEIGHBOURS = 5  # `_evolve`: find_related_memories(note.content, k=5)
CONSOLIDATE_EVERY = 100  # evo_threshold

ANALYZE_SCHEMA = {"type": "object", "properties": {
    "keywords": {"type": "array", "items": {"type": "string"}}, "context": {"type": "string"},
    "tags": {"type": "array", "items": {"type": "string"}}},
    "required": ["keywords", "context", "tags"], "additionalProperties": False}
EVOLVE_SCHEMA = {"type": "object", "properties": {
    "should_evolve": {"type": "boolean"}, "actions": {"type": "array", "items": {"type": "string"}},
    "suggested_connections": {"type": "array", "items": {"type": "integer"}},
    "tags_to_update": {"type": "array", "items": {"type": "string"}},
    "new_context_neighborhood": {"type": "array", "items": {"type": "string"}},
    "new_tags_neighborhood": {"type": "array", "items": {"type": "array", "items": {"type": "string"}}}},
    "required": ["should_evolve", "actions", "suggested_connections", "tags_to_update",
                 "new_context_neighborhood", "new_tags_neighborhood"], "additionalProperties": False}
KEYWORDS_SCHEMA = {"type": "object", "properties": {"keywords": {"type": "string"}}, "required": ["keywords"],
                   "additionalProperties": False}


@dataclass
class Note:
    content: str
    timestamp: str
    keywords: List[str] = field(default_factory=list)
    context: str = "General"
    tags: List[str] = field(default_factory=list)
    links: List[int] = field(default_factory=list)
    id: str = field(default_factory=lambda: str(uuid.uuid4()))


def note_document(note: Note) -> str:
    return ("content:" + note.content + " context:" + note.context + " keywords: " + ", ".join(note.keywords)
            + " tags: " + ", ".join(note.tags))


def _shown(note: Note) -> str:
    """As `find_related_memories_raw` writes a note for the answering model."""
    return ("talk start time:" + note.timestamp + "memory content: " + note.content + "memory context: "
            + note.context + "memory keywords: " + str(note.keywords) + "memory tags: " + str(note.tags))


class AMem(WrittenMemory):
    name = AMEM

    def __init__(self, options: Dict[str, str], llm: LLM, embedder: Optional[Embedder]) -> None:
        super().__init__(llm, embedder)
        known_options(options, ("k", "units", "query", "refresh", "retriever"), AMEM)
        self.k = option_int(options, "k", 10)
        self.units = options.get("units", "said")
        self.query = options.get("query", "text")
        self.refresh = options.get("refresh", "0") == "1"
        if self.units not in ("said", "all") or self.query not in ("text", "keywords"):
            raise ValueError("a-mem: units= is said or all; query= is text or keywords")
        self.notes: List[Note] = []  # in the order they were added; a link is a place in it
        self.evolved = 0

    def settings(self) -> Dict[str, Any]:
        return {"k": self.k, "units": self.units, "query": self.query, "refresh": self.refresh,
                "retriever": self.index.kind, "code": "WujiangXu/AgenticMemory f9a173de"}

    def remember(self, session: Dict[str, Any]) -> None:
        for unit in units_of(session, session.get("owner", "the person")):
            if self.units == "said" and unit.items[0].get("role") not in SAID:
                continue
            at = unit.items[0].get("virtual_time") or session["at"]
            self._add(Note(content=unit.text, timestamp=at))

    def _related(self, query: str, k: int) -> List[int]:
        return [int(key) for key, _ in self.index.search(query, k)]

    def _add(self, note: Note) -> None:
        analysed = self.ask("note construction", SYSTEM, ANALYZE_PROMPT + note.content, ANALYZE_SCHEMA)
        if analysed:
            note.keywords = analysed["keywords"]
            note.context = analysed["context"] or "General"
            note.tags = analysed["tags"]
        indices = self._related(note.content, NEIGHBOURS)
        shown = "".join(
            "memory index:" + str(i) + "\t talk start time:" + self.notes[i].timestamp + "\t memory content: "
            + self.notes[i].content + "\t memory context: " + self.notes[i].context + "\t memory keywords: "
            + str(self.notes[i].keywords) + "\t memory tags: " + str(self.notes[i].tags) + "\n" for i in indices)
        prompt = EVOLUTION_PROMPT.format(context=note.context, content=note.content, keywords=note.keywords,
                                         nearest_neighbors_memories=shown, neighbor_number=len(indices))
        decided = self.ask("link and evolve", SYSTEM, prompt, EVOLVE_SCHEMA)
        evolved = bool(decided and decided["should_evolve"])
        if evolved:
            for action in decided["actions"]:
                if action == "strengthen":
                    note.links.extend(i for i in decided["suggested_connections"] if i in indices)
                    if decided["tags_to_update"]:
                        note.tags = decided["tags_to_update"]
                elif action == "update_neighbor":
                    tags, contexts = decided["new_tags_neighborhood"], decided["new_context_neighborhood"]
                    for position in range(min(len(indices), len(tags))):
                        neighbour = self.notes[indices[position]]
                        if tags[position]:
                            neighbour.tags = tags[position]
                        if position < len(contexts) and contexts[position]:
                            neighbour.context = contexts[position]
                        if self.refresh:
                            self.index.put(str(indices[position]), note_document(neighbour))
        self.notes.append(note)
        self.index.put(str(len(self.notes) - 1), note_document(note))
        self.note(event="note", place=len(self.notes) - 1, content=note.content, keywords=note.keywords,
                  context=note.context, tags=note.tags, links=note.links, evolved=evolved)
        if evolved:
            self.evolved += 1
            if self.evolved % CONSOLIDATE_EVERY == 0:
                self.index = make_index(self.embedder)
                for place, kept in enumerate(self.notes):
                    document = note_document(kept) if self.refresh else (
                        kept.content + " , " + f"{kept.context} {' '.join(kept.keywords)} {' '.join(kept.tags)}")
                    self.index.put(str(place), document)
                self.note(event="consolidated", notes=len(self.notes))

    def recall(self, now: Dict[str, Any]) -> List[Dict[str, Any]]:
        query = query_of(now, now.get("owner", "the person"))
        if query and self.query == "keywords":
            prompt = query_keywords_prompt(query)
            got = self.ask("query keywords", SYSTEM, prompt, KEYWORDS_SCHEMA)
            query = got["keywords"] if got else query
        hits = self._related(query, self.k) if query else []
        lines: List[str] = []
        for i in hits:
            lines.append(_shown(self.notes[i]))
            for j, linked in enumerate(self.notes[i].links):
                lines.append(_shown(self.notes[linked]))
                if j >= self.k:
                    break
        self.last = {"notes": len(self.notes), "found": len(hits), "shown": len(lines), "retriever": self.index.kind}
        self.note(event="recall", query=query, found=hits)
        latest = max((self.notes[i].timestamp for i in hits), default=now.get("at", ""))
        return notes_shown(lines, latest)
