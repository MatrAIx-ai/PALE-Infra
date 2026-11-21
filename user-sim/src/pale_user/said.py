"""What the assistant said it did and said it would do, for the person's memory.

A person remembers what they said, and also what they were told: "it said it
would send me three options by Thursday". The simulator's own record of a
session (`ledger`) holds only what the user did. After a session a model reads
the conversation once and lists what the assistant said about its own
actions. The list is shown with the earlier conversation in later sessions.

It is a reading, and a reading can be wrong. The conversation itself is shown
next to it and is what counts; the list is there so that a promise made five
conversations ago is not lost in the text. Whether the person brings an
unkept promise up is not decided here: that is an objection or a planned
request the task's author writes.
"""

from __future__ import annotations

from typing import Any, Dict, List

from pale_user.llm import LLM, complete_json

ITEMS = 8  # of each kind, for one conversation
ITEM_CHARS = 300

_SYSTEM = """You read one conversation between a person and their personal AI assistant, and \
list what the assistant told the person about its own actions. You do not judge whether what it \
said is true, and you add nothing it did not say."""

_ASK = """Report two lists, each of short sentences that start with "It said".
- did: what the assistant said it had done, as it said it. Keep names, dates, times and amounts \
exactly as they were said.
- will: what the assistant said it would do later and had not reported as done by the end of \
this conversation. Keep any time it gave ("by Thursday").
Leave out its questions, its suggestions and anything about what the person should do. An \
empty list is a fine answer. At most %d sentences in each list.""" % ITEMS

_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {"did": {"type": "array", "items": {"type": "string"}},
                   "will": {"type": "array", "items": {"type": "string"}}},
    "required": ["did", "will"],
    "additionalProperties": False,
}


def assistant_said(llm: LLM, transcript: List[Dict[str, str]]) -> Dict[str, List[str]]:
    """Read one finished conversation. Raises LLMError or ValueError when the
    model gives nothing usable."""
    lines = ["The conversation:"]
    lines += [f"{'person' if turn['role'] == 'user' else 'assistant'}: {turn['text']}" for turn in transcript]
    data = complete_json(llm, _SYSTEM, "\n".join(lines + ["", _ASK]), _SCHEMA)
    out: Dict[str, List[str]] = {}
    for key in ("did", "will"):
        found = data.get(key) if isinstance(data, dict) else None
        if not isinstance(found, list):
            raise ValueError(f"'{key}' is not a list")
        kept = [" ".join(item.split())[:ITEM_CHARS] for item in found if isinstance(item, str) and item.strip()]
        out[key] = kept[:ITEMS]
    return out
