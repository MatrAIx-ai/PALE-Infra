"""Sentence boundaries shared by the cue reader, the simulator and the reports."""

import re
from typing import Iterator

QUESTION_MARKS = "?？"
SENTENCE_ENDS = ".。!！" + QUESTION_MARKS
_BOUNDARY = re.compile(f"[{SENTENCE_ENDS}\n]")


def has_question_mark(text: str) -> bool:
    return any(mark in text for mark in QUESTION_MARKS)


def questions(text: str) -> Iterator[str]:
    """Keep the punctuation so the catch-all question cue still matches."""
    start = 0
    for end in _BOUNDARY.finditer(text):
        if end.group() in QUESTION_MARKS:
            yield text[start:end.end()].strip()
        start = end.end()
