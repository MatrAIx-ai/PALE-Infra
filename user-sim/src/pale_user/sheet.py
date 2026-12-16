"""Material for measuring human-likeness with people.

A reviewing model's opinion of whether a message "sounds human" is a weak
signal. The measurement that counts is made by people who do not know which
messages are simulated. This module prepares what they are given:

- a sheet of messages with an id and nothing else, in shuffled order, with
  real messages mixed in when a file of them is supplied;
- a key, kept apart, that says where each message came from;
- surface figures (length, punctuation, capitalization) for the simulated and
  the real messages side by side.

It measures nothing by itself.
"""

from __future__ import annotations

import csv
import random
import statistics
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from pale_user.interfaces import RESULT_MESSAGE
from pale_user.punctuation import SENTENCE_ENDS, has_question_mark
from pale_user.review import _norm, read_run
from pale_user.schema import UserTask

ORIGIN_SIMULATED = "simulated"
ORIGIN_REAL = "real"

# How a simulated message came about.
HOW_MODEL = "written by the model"
HOW_AUTHOR = "the author's wording, said by the model"
HOW_MIXED = "the model's words with a planned request in the author's words"
HOW_CODE = "decided by code"
HOW_OPENING = "opening"


def _fixed(task: UserTask) -> set:
    return {_norm(text) for text in (
        [f.say for f in task.facts if f.say] + [r.say for r in task.redirects]
        + [a.say for a in task.approvals] + [task.approval_default.say]
        + [c.say for c in task.corrections] + [f.say for f in task.followups]
        + [o.say for o in task.openings]
        + [p for options in task.persona.phrases.values() for p in options]
    ) if text}


def simulated_messages(task: UserTask, log: Any) -> List[Dict[str, Any]]:
    """Every message the user sent in one run record, with how it came about."""
    fixed = _fixed(task)
    planned = {f.id for f in task.followups}
    out = []
    for record in read_run(log):
        text = record.get("text")
        if not text:
            continue
        if record["event"] == "opening":
            how = HOW_OPENING
        elif record.get("type") != RESULT_MESSAGE:
            continue
        elif record.get("source") != "roleplay":
            how = HOW_CODE
        elif _norm(text) in fixed:
            how = HOW_AUTHOR
        elif planned.intersection(record.get("rules") or []):
            # Part of this message is the author's, word for word.
            how = HOW_MIXED
        else:
            how = HOW_MODEL
        out.append({
            "origin": ORIGIN_SIMULATED, "text": text, "how": how, "run": str(log),
            "session": record["session"], "player": record.get("player", ""),
        })
    return out


def real_messages(path: Any) -> List[Dict[str, Any]]:
    """One real message per line. Empty lines and lines starting with # are skipped."""
    out = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        text = line.strip()
        if text and not text.startswith("#"):
            out.append({"origin": ORIGIN_REAL, "text": text, "how": "", "run": str(path),
                        "session": "", "player": ""})
    return out


def surface(messages: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """Figures that can be compared without anyone's judgment."""
    texts = [m["text"] for m in messages]
    if not texts:
        return {"messages": 0}
    words = [len(t.split()) for t in texts]

    def share(test: Any) -> float:
        return round(sum(1 for t in texts if test(t)) / len(texts), 2)

    return {
        "messages": len(texts),
        "words_mean": round(statistics.mean(words), 1),
        "words_median": statistics.median(words),
        "words_longest": max(words),
        "share_ending_with_full_stop": share(lambda t: t.rstrip().endswith((".", "。"))),
        "share_starting_lowercase": share(lambda t: t.lstrip()[:1].islower()),
        "share_with_question_mark": share(has_question_mark),
        "share_of_one_sentence": share(
            lambda t: sum(t.count(mark) for mark in SENTENCE_ENDS) <= 1 and "\n" not in t
        ),
        "share_with_a_comma": share(lambda t: "," in t or "，" in t),
    }


def write_sheet(
    messages: Sequence[Dict[str, Any]], sheet: Any, key: Any, seed: int = 0,
) -> int:
    """Write the sheet raters see and the key they do not. Returns the count.

    Within the simulated messages, and within the real ones, the same text is
    listed once however often it was said. A line that occurs in both groups
    is listed once for each, since the key has to say where each row came from.
    """
    seen, unique = set(), []
    for message in messages:
        # The text itself, not its words only: "?" and "!!" are different messages.
        mark = (message["origin"], " ".join(message["text"].split()).casefold())
        if mark not in seen:
            seen.add(mark)
            unique.append(message)
    order = list(unique)
    random.Random(seed).shuffle(order)
    with Path(sheet).open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["id", "message", "written_by_a_person_1_to_5", "why"])
        for number, message in enumerate(order, 1):
            writer.writerow([f"m{number:03d}", message["text"], "", ""])
    with Path(key).open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["id", "origin", "how", "words", "session", "player", "run"])
        for number, message in enumerate(order, 1):
            writer.writerow([
                f"m{number:03d}", message["origin"], message["how"], len(message["text"].split()),
                message["session"], message["player"], message["run"],
            ])
    return len(order)
