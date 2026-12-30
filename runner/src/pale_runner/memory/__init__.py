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
`text`. Both dicts also carry `owner`, the person's name.

The conversation in progress is always shown whole; a memory decides what
the agent sees of the conversations before it. The memories here:

    full          everything, as the agent saw it (the default)
    transcripts   only what was said
    none          nothing
    fifo          the most recent k units (selective.py)
    rag           the k units most like the conversation in progress (selective.py)
    a-mem, mem0, lightmem   memory systems from the literature, which write
                  notes with a model and retrieve them (their own modules)
    search        nothing of the conversations before the task is shown; the
                  agent has tools to search them and read one (search.py)
    own           the one the agent's own program keeps; the runner shows
                  nothing, and tells the program when a conversation has
                  ended (own.py)

`make_memory` builds one from a `MemorySpec`. A memory that uses a model or an
embedder says what answered (`served`), and writes what it stored and what it
gave back into the record (`memory.jsonl`, through `journal`).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

FULL = "full"
TRANSCRIPTS = "transcripts"
NONE = "none"

OMITTED = "(left out of your memory: it no longer fits)"


class Memory:
    name = "memory"
    # What the last `recall` did that a reader of the record should know,
    # such as how much was left out. Written to `turns.jsonl`.
    last: Optional[Dict[str, Any]] = None
    # Set by the runner: where a memory writes what it stored and gave back.
    journal: Optional[Callable[[Dict[str, Any]], None]] = None

    def settings(self) -> Dict[str, Any]:
        """How this memory was set up, for `run.json`."""
        return {}

    def served(self) -> Dict[str, Any]:
        """Who answered the memory's own requests (its model, its embedder)."""
        return {}

    def faults(self) -> List[str]:
        """Failures of the memory's own equipment (its model), which make a run
        not evidence about the agent."""
        return []

    def note(self, **record: Any) -> None:
        if self.journal is not None:
            self.journal(record)

    def remember(self, session: Dict[str, Any]) -> None:
        raise NotImplementedError

    def recall(self, now: Dict[str, Any]) -> List[Dict[str, Any]]:
        raise NotImplementedError

    def tools(self) -> List[Dict[str, Any]]:
        """Tools this memory gives the agent to look things up with, in the
        form of the runner's own tools (`name`, `description`, `inputSchema`,
        `read_only`, `app`: None). Most memories have none."""
        return []

    def call(self, tool: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        """Answer a call of one of `tools()`."""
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


FIFO, RAG, AMEM, MEM0, LIGHTMEM = "fifo", "rag", "a-mem", "mem0", "lightmem"
OWN = "own"
SEARCH = "search"
KINDS = (FULL, TRANSCRIPTS, NONE, FIFO, RAG, SEARCH, AMEM, MEM0, LIGHTMEM, OWN)
NEEDS_MODEL = (AMEM, MEM0, LIGHTMEM)
RETRIEVES = (RAG,) + NEEDS_MODEL


@dataclass
class MemorySpec:
    """A memory as the command line names it: `--memory NAME`, any number of
    `--memory-option KEY=VALUE`, `--memory-model PROVIDER:MODEL` for the
    memories that write with a model, and `--embedder PROVIDER:MODEL` for
    retrieval by embeddings (without it, a memory that retrieves needs
    `retriever=bm25`, said so)."""

    name: str = FULL
    options: Dict[str, str] = field(default_factory=dict)
    model: Optional[str] = None
    embedder: Optional[str] = None

    def check(self) -> None:
        if self.name not in KINDS:
            raise ValueError(f"unknown memory: {self.name!r} (known: {', '.join(KINDS)})")
        if self.name in NEEDS_MODEL and not self.model:
            raise ValueError(f"the memory {self.name} writes with a model: give --memory-model PROVIDER:MODEL")
        if self.name not in NEEDS_MODEL and self.model:
            raise ValueError(f"the memory {self.name} uses no model; --memory-model is for {', '.join(NEEDS_MODEL)}")
        if self.name not in RETRIEVES and (self.embedder or "retriever" in self.options):
            raise ValueError(f"the memory {self.name} retrieves nothing; --embedder and retriever= are not for it")
        if self.name in RETRIEVES:
            chosen = self.options.get("retriever")
            if chosen not in (None, "embeddings", "bm25"):
                raise ValueError("retriever= is embeddings or bm25")
            if chosen == "bm25" and self.embedder:
                raise ValueError("retriever=bm25 and --embedder name two retrievers; give one")
            if chosen != "bm25" and not self.embedder:
                raise ValueError(f"the memory {self.name} retrieves by embeddings: give --embedder PROVIDER:MODEL, "
                                 "or name the lexical retriever in its place with --memory-option retriever=bm25")

    def to_dict(self) -> Dict[str, Any]:
        return {"name": self.name, "options": dict(sorted(self.options.items())), "model": self.model,
                "embedder": self.embedder}


def option_int(options: Dict[str, str], key: str, default: int, least: int = 1) -> int:
    raw = options.get(key)
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError:
        raise ValueError(f"memory option {key} must be a whole number, got {raw!r}") from None
    if value < least:
        raise ValueError(f"memory option {key} must be at least {least}")
    return value


def known_options(options: Dict[str, str], known: tuple, name: str) -> None:
    unknown = sorted(set(options) - set(known))
    if unknown:
        raise ValueError(f"the memory {name} has no option {', '.join(unknown)} (it has: {', '.join(known) or 'none'})")


def make_memory(spec: Any, agent: Any = None) -> Memory:
    """The memory a `MemorySpec` (or just a name, for the three without
    settings) describes. `agent` is the agent it is for, which `own` needs."""
    if isinstance(spec, str):
        spec = MemorySpec(spec)
    spec.check()
    if spec.name == FULL:
        known_options(spec.options, ("limit",), spec.name)
        if "limit" not in spec.options:
            return FullContext()
        try:
            limit = int(spec.options["limit"])
        except ValueError:
            limit = 0
        if limit < 1000:
            raise ValueError("the memory full: limit is a number of characters, 1000 or more")
        return FullContext(limit)
    if spec.name in (TRANSCRIPTS, NONE):
        known_options(spec.options, (), spec.name)
        return {TRANSCRIPTS: Transcripts, NONE: NoMemory}[spec.name]()
    if spec.name == OWN:
        known_options(spec.options, (), spec.name)
        from pale_runner.memory.own import Own

        return Own(agent)
    embedder = None
    if spec.embedder:
        from pale_runner.memory.embeddings import make_embedder

        embedder = make_embedder(spec.embedder)
    if spec.name == SEARCH:
        from pale_runner.memory.search import Search

        return Search(spec.options)
    if spec.name == FIFO:
        from pale_runner.memory.selective import Fifo

        return Fifo(spec.options)
    if spec.name == RAG:
        from pale_runner.memory.selective import Rag

        return Rag(spec.options, embedder)
    from pale_user.llm import make_llm

    llm = make_llm(spec.model)
    if spec.name == AMEM:
        from pale_runner.memory.amem import AMem

        return AMem(spec.options, llm, embedder)
    if spec.name == MEM0:
        from pale_runner.memory.mem0 import Mem0

        return Mem0(spec.options, llm, embedder)
    from pale_runner.memory.lightmem import LightMem

    return LightMem(spec.options, llm, embedder)
