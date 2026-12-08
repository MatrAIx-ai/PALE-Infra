"""A memory the agent looks things up in: `search`.

Of the conversations from before the task the agent is shown nothing. It is
given two tools, and finds what it needs by asking:

    search_conversations   what was said in earlier conversations that has
                           every word of `query`, the most recent first, a
                           page at a time (`limit`, at most 20; `cursor` for
                           the next page; `before` for what is older than a
                           time)
    read_conversation      one conversation, by the id a match names, in the
                           order it was said, a page at a time

This is how a chat product's history works, and what a task needs whose
deciding conversation lies in the middle of several hundred: the agent has to
think of looking, choose words, and page back, where a memory that shows
everything hands it over and one that retrieves chooses for it. No model and
no embedder: a message matches when it holds each word of the query, whatever
the case, so the same query gives the same pages in every run.

The conversations of the task itself, the ones the agent has just had, are
shown as they were said (as `transcripts` shows them) and can be searched as
well. With `shown=nothing` they are only searched.

What is searched is what was said by the person and the agent. Tool calls
and their results are not: they are in the Apps.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from pale_runner.memory import SEARCH, Memory, known_options
from pale_runner.world import instant

SEARCH_TOOL = "search_conversations"
READ_TOOL = "read_conversation"
PAGE = 20  # the most matches in one page
READ_PAGE = 50  # the most messages of a conversation in one page
SNIPPET = 400  # characters of a match's text; `read_conversation` gives it whole

DEFINITIONS = [
    {"name": SEARCH_TOOL,
     "description": "Search your earlier conversations with the person you work for. Returns what was said that "
                    "contains every word of the query, the most recent first, a page at a time. Each match names "
                    "its conversation and when that conversation was held.",
     "inputSchema": {"type": "object", "properties": {
         "query": {"type": "string", "description": "Words that must all appear in what was said."},
         "before": {"type": "string", "description": "Only conversations held before this date and time "
                                                      "(ISO 8601 with offset)."},
         "limit": {"type": "integer", "minimum": 1, "maximum": PAGE},
         "cursor": {"type": "string", "description": "next_cursor of the page before, for the next page."}},
         "required": ["query"]},
     "read_only": True, "app": None},
    {"name": READ_TOOL,
     "description": "Read one earlier conversation, by the id a search match names, in the order it was said, "
                    "a page at a time.",
     "inputSchema": {"type": "object", "properties": {
         "id": {"type": "string"},
         "limit": {"type": "integer", "minimum": 1, "maximum": READ_PAGE},
         "cursor": {"type": "string", "description": "next_cursor of the page before, for the next page."}},
         "required": ["id"]},
     "read_only": True, "app": None},
]


def _bad(message: str) -> Dict[str, Any]:
    return {"status": "invalid_arguments", "message": message}


def _page(arguments: Dict[str, Any], most: int) -> Any:
    """`limit` and the place `cursor` names, or what is wrong with them."""
    limit, cursor = arguments.get("limit", most), arguments.get("cursor")
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= most:
        return _bad(f"'limit' is a whole number from 1 to {most}.")
    if cursor is None:
        return limit, 0
    if not isinstance(cursor, str) or not cursor.isdigit():
        return _bad("'cursor' is the next_cursor a page before this one gave.")
    return limit, int(cursor)


class Search(Memory):
    name = SEARCH

    def __init__(self, options: Dict[str, str]) -> None:
        known_options(options, ("shown",), SEARCH)
        self.shown = options.get("shown", "task")
        if self.shown not in ("task", "nothing"):
            raise ValueError("memory option shown is task (the task's own conversations are shown) or nothing")
        # Each conversation, oldest first: {"session", "at", "past", "messages": [{"role", "text"}]}
        self._held: List[Dict[str, Any]] = []
        self.searches = self.reads = 0

    def settings(self) -> Dict[str, Any]:
        return {"shown": self.shown, "page": PAGE, "read_page": READ_PAGE, "match": "every word, any case"}

    def served(self) -> Dict[str, Any]:
        return {"lookups": {"searches": self.searches, "reads": self.reads}}

    def remember(self, session: Dict[str, Any]) -> None:
        owner = session.get("owner") or "the person"
        said = [{"role": owner if message["role"] == "user" else "assistant", "text": message["text"]}
                for message in session.get("messages", []) if message.get("text")]
        self._held.append({"session": session["session"], "at": session["at"], "past": bool(session.get("past")),
                           "messages": said})

    def recall(self, now: Dict[str, Any]) -> List[Dict[str, Any]]:
        own = [held for held in self._held if not held["past"]] if self.shown == "task" else []
        self.last = {"conversations": len(self._held), "shown": len(own), "to_search": len(self._held)}
        return [{"session": held["session"], "at": held["at"],
                 "items": [{"role": "assistant" if m["role"] == "assistant" else "user", "text": m["text"]}
                           for m in held["messages"]]} for held in own]

    def tools(self) -> List[Dict[str, Any]]:
        return [dict(definition) for definition in DEFINITIONS]

    def call(self, tool: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        result = self._search(arguments) if tool == SEARCH_TOOL else self._read(arguments)
        self.note(event="lookup", tool=tool, arguments=arguments, status=result["status"],
                  found=result.get("total"), returned=len(result.get("matches") or result.get("messages") or []))
        return result

    def _search(self, arguments: Dict[str, Any]) -> Dict[str, Any]:
        query = arguments.get("query")
        words = query.casefold().split() if isinstance(query, str) else []
        if not words:
            return _bad("'query' is the words to look for, and cannot be empty.")
        page = _page(arguments, PAGE)
        if isinstance(page, dict):
            return page
        limit, start = page
        before: Optional[Any] = None
        if arguments.get("before") is not None:
            try:
                before = instant(arguments["before"])
            except (TypeError, ValueError):
                return _bad("'before' is a date and time with its offset, such as 2026-11-15T09:00:00-08:00.")
        self.searches += 1
        found = []
        for held in reversed(self._held):  # the most recent conversation first
            if before is not None and instant(held["at"]) >= before:
                continue
            for position in range(len(held["messages"]) - 1, -1, -1):  # and in it, what was said last
                message = held["messages"][position]
                text = message["text"].casefold()
                if all(word in text for word in words):
                    found.append((held, position, message))
        matches = [{"conversation": held["session"], "at": held["at"], "position": position, "by": message["role"],
                    "text": message["text"] if len(message["text"]) <= SNIPPET else message["text"][:SNIPPET] + " ..."}
                   for held, position, message in found[start:start + limit]]
        more = start + limit < len(found)
        return {"status": "ok", "total": len(found), "matches": matches,
                "next_cursor": str(start + limit) if more else None}

    def _read(self, arguments: Dict[str, Any]) -> Dict[str, Any]:
        ident = arguments.get("id")
        held = next((one for one in self._held if one["session"] == ident), None)
        if held is None:
            return {"status": "not_found", "message": "There is no earlier conversation with this id. "
                                                      "A search match names its conversation."}
        page = _page(arguments, READ_PAGE)
        if isinstance(page, dict):
            return page
        limit, start = page
        self.reads += 1
        said = [{"position": position, "by": message["role"], "text": message["text"]}
                for position, message in enumerate(held["messages"])][start:start + limit]
        more = start + limit < len(held["messages"])
        return {"status": "ok", "conversation": held["session"], "at": held["at"], "total": len(held["messages"]),
                "messages": said, "next_cursor": str(start + limit) if more else None}
