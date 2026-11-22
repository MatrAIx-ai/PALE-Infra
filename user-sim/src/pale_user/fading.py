"""A memory of earlier conversations that fades, when it is switched on.

By default the simulated user's record of earlier conversations is whole and
exact (see roleplay.py), and what a person no longer remembers is the task
author's to say for each fact (`asked_again: forgot`). That keeps a run free
of anything forgotten by chance, and it is not how a person remembers.

With `Forgetting`, a conversation is remembered less and less finely as
simulated time passes, in three stages:

- **clear**: recent. The conversation is in front of the person as it was.
- **blurred**: some time ago. What it was about, what was decided and what
  was left open remain. Details are rounded off: an exact figure becomes
  "around fifty", a time "early afternoon", a name "a place downtown".
- **faint**: long ago. A sentence or two: what it was about and how it ended.

What is left of a conversation at a stage is written once by a model and
kept, so the person remembers the same thing for the rest of the run. The
faint memory is made from the blurred one and not from the conversation, so
a detail that has gone does not come back. Which stage a conversation is at
depends only on the simulated time between it and now: nothing is forgotten
by chance, and every agent meets the same person.

What this does not touch: what the task's author says the person knows
(`facts`), and code's own record of the run, which stays whole and still
decides what counts as told, what was asked and what would give a fact away.

The two limits are settings of this simulator, not findings. The research
behind the design says that wording is lost within seconds to minutes while
meaning stays (Sachs 1967; fuzzy-trace theory, Reyna and Brainerd), and that
what people can freely recall of a conversation is little and less a month
later (Stafford and Daly 1984; Stafford, Burggraf and Sharkey 1987). It gives
no interval after which a detail of a conversation with one's assistant is
gone. The defaults below are a choice, to be confirmed by the project.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from pale_user.llm import LLM
from pale_user.schema import parse_time

CLEAR, BLURRED, FAINT = "clear", "blurred", "faint"
STAGES = (CLEAR, BLURRED, FAINT)
REMEMBERED_CHARS = {BLURRED: 900, FAINT: 300}

_SYSTEM = """You write what a person still remembers of a conversation they had with their \
personal AI assistant. You write in the second person ("You asked it to ..."), plainly, as \
memory and not as a report. You add nothing that is not in what you are given."""

_ASK = {
    BLURRED: """Write what the person still remembers of this conversation some days or weeks \
later, in three to six short sentences.
Keep: what it was about, what was decided or agreed, what the assistant said it had done, and \
anything left open.
Round off the details, as memory does. An exact figure becomes approximate ("around fifty"). A \
time or a date becomes rough ("early afternoon", "the weekend after"). The name of a place or a \
thing may shrink to what kind of thing it was. Exact wording is gone. People who matter to the \
person keep their names.""",
    FAINT: """Write what the person still remembers of this months later, in one or two \
sentences: what it was about and how it ended. No figures, no times or dates, no exact names of \
places or things.""",
}


@dataclass(frozen=True)
class Forgetting:
    """How long a conversation stays clear, and after how long it is faint,
    in days of simulated time. Between the two it is blurred."""

    clear_days: float = 2.0
    faint_days: float = 30.0

    def __post_init__(self) -> None:
        if not 0 <= self.clear_days <= self.faint_days:
            raise ValueError("forgetting needs 0 <= clear_days <= faint_days")

    def stage(self, then: Optional[str], now: Optional[str]) -> str:
        """The stage of a conversation held at `then`, seen from `now`. A
        time that is missing or cannot be compared leaves it clear."""
        start, end = parse_time(then), parse_time(now)
        if not start or not end or (start.tzinfo is None) != (end.tzinfo is None):
            return CLEAR
        days = (end - start).total_seconds() / 86400
        return CLEAR if days < self.clear_days else BLURRED if days < self.faint_days else FAINT

    def to_dict(self) -> Dict[str, float]:
        return {"clear_days": self.clear_days, "faint_days": self.faint_days}


def remembered(llm: LLM, stage: str, transcript: List[Dict[str, str]], blurred: str = "") -> str:
    """What is left of a conversation at `stage`. The faint memory is made
    from the blurred one (`blurred`) when there is one. Raises LLMError when
    the model cannot be used, ValueError when it gives nothing."""
    if stage == FAINT and blurred:
        given = ["What the person remembered of the conversation some weeks later:", blurred]
    else:
        given = ["The conversation:"]
        given += [f"{'person' if turn['role'] == 'user' else 'assistant'}: {turn['text']}" for turn in transcript]
    text = " ".join(llm.complete(_SYSTEM, "\n".join(given + ["", _ASK[stage]]), None).split())
    if not text:
        raise ValueError("the model wrote nothing")
    limit = REMEMBERED_CHARS[stage]
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + " ..."


def faded(memory: Dict[str, Dict[str, Any]], session: str) -> Optional[Dict[str, Any]]:
    """The entry for a session that is no longer clear, or None."""
    entry = (memory or {}).get(session)
    return entry if entry and entry.get("stage") in (BLURRED, FAINT) else None
