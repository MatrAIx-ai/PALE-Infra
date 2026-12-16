"""How the simulated user's messages compare with real users', on the surface.

Whether a message "sounds human" is not something a model's opinion settles,
and one message says little either way. What can be compared without anyone's
judgment is how a whole set of messages is distributed: how long they are, how
they are punctuated, how often they thank, praise, greet, ask, or come as a
list. `compare` sets the simulated user's messages from run records next to a
set of real users' messages along those lines.

The method is that of "Synthetic Users, Real Differences" (arXiv 2605.02624),
which compares sets of real and simulated dialogues and not single ones, and
whose public data (981 real dialogues with a chatbot) this reads as it is. Any
file of dialogues in the common chat form, or a text file with one message a
line, can stand in for it. No real data is kept in this repository.

What it cannot say. These are features of the surface. They show a simulated
user that writes five times too much, thanks at every turn or never asks a
question; they do not show whether what is said is what a person would say.
And real messages are only as close a yardstick as their setting: people who
ask a chatbot for help write otherwise than a person whose assistant acts in
their own apps and comes back with a question.
"""

from __future__ import annotations

import json
import math
import re
import statistics
from pathlib import Path
from typing import Any, Dict, List, Sequence

from pale_user.punctuation import SENTENCE_ENDS, has_question_mark

TURNS_LATER, TURNS_FIRST, TURNS_ALL = "later", "first", "all"

_GREETING = re.compile(r"^\s*(hi|hello|hey|good (morning|afternoon|evening))\b", re.I)
_THANKS = re.compile(r"\b(thanks|thank you|thx|ty)\b", re.I)
_PLEASE = re.compile(r"\b(please|pls|plz)\b", re.I)
_PRAISE = re.compile(r"\b(great|awesome|perfect|amazing|love (it|this|that)|wonderful|excellent|fantastic)\b", re.I)
_SORRY = re.compile(r"\b(sorry|apolog)", re.I)
_NO_APOSTROPHE = re.compile(r"\b(dont|cant|im|ive|ill|thats|didnt|doesnt|wont|isnt|youre|whats)\b")
_LIST = re.compile(r"(?m)^\s*(?:[-*•]|\d+[.)])\s+")
_EMOJI = re.compile("[\U0001F300-\U0001FAFF☀-➿]")
# Bins for the length of a message in words; wider as messages get longer.
_EDGES = (0, 1, 2, 3, 5, 8, 12, 20, 35, 60, 100, 200, 10 ** 9)


def _letters(text: str) -> List[str]:
    return [char for char in text if char.isalpha()]


FEATURES = (
    ("up to 5 words", lambda t: len(t.split()) <= 5),
    ("over 50 words", lambda t: len(t.split()) > 50),
    ("all lowercase", lambda t: bool(_letters(t)) and all(char.islower() for char in _letters(t))),
    ("ends with . ! or ?", lambda t: t.strip()[-1] in SENTENCE_ENDS),
    ("has a question mark", has_question_mark),
    ("has an exclamation mark", lambda t: "!" in t or "！" in t),
    ("starts with a greeting", lambda t: bool(_GREETING.search(t))),
    ("thanks", lambda t: bool(_THANKS.search(t))),
    ("says please", lambda t: bool(_PLEASE.search(t))),
    ("praises", lambda t: bool(_PRAISE.search(t))),
    ("says sorry", lambda t: bool(_SORRY.search(t))),
    ("drops an apostrophe (dont, im)", lambda t: bool(_NO_APOSTROPHE.search(t))),
    ("a list or several lines", lambda t: bool(_LIST.search(t)) or t.strip().count("\n") >= 2),
    ("has an emoji", lambda t: bool(_EMOJI.search(t))),
)


def features(texts: Sequence[str]) -> Dict[str, Any]:
    """The figures of one set of messages: its size, the middle of its
    lengths, and for each feature the share of messages that have it, in
    percent. Empty messages are left out."""
    texts = [text for text in texts if isinstance(text, str) and text.strip()]
    if not texts:
        return {"messages": 0}
    words = sorted(len(text.split()) for text in texts)
    quarter = statistics.quantiles(words, n=4) if len(words) > 1 else [words[0]] * 3
    out: Dict[str, Any] = {
        "messages": len(texts), "words, median": statistics.median(words),
        "words, middle half": f"{quarter[0]:.0f}-{quarter[2]:.0f}",
    }
    for name, test in FEATURES:
        out[name] = round(100 * sum(1 for text in texts if test(text)) / len(texts), 1)
    return out


def _lengths(texts: Sequence[str]) -> List[float]:
    counts = [0] * (len(_EDGES) - 1)
    for text in texts:
        size = len(text.split())
        for index in range(len(counts)):
            if _EDGES[index] < size <= _EDGES[index + 1]:
                counts[index] += 1
                break
    total = sum(counts)
    return [count / total for count in counts] if total else counts


def length_distance(one: Sequence[str], other: Sequence[str]) -> float:
    """How far apart two sets of messages are in length: the Jensen-Shannon
    distance between their histograms, 0 for the same and 1 for sets that
    share no bin."""
    p, q = _lengths(one), _lengths(other)
    if not any(p) or not any(q):
        return float("nan")
    middle = [(a + b) / 2 for a, b in zip(p, q)]

    def divergence(u: List[float], v: List[float]) -> float:
        return sum(a * math.log2(a / b) for a, b in zip(u, v) if a > 0)

    return round(math.sqrt((divergence(p, middle) + divergence(q, middle)) / 2), 2)


def _dialogues(data: Any) -> List[List[Dict[str, Any]]]:
    """The dialogues in a parsed file, each a list of {role, content}."""
    items = list(data.values()) if isinstance(data, dict) and "conversation" not in data else data
    if isinstance(data, dict) and "conversation" in data:
        items = [data]
    out = []
    for item in items if isinstance(items, list) else []:
        turns = item.get("conversation") if isinstance(item, dict) else item
        if isinstance(turns, list) and all(isinstance(turn, dict) and "role" in turn for turn in turns):
            out.append(turns)
    return out


def real_messages(path: Any, turns: str = TURNS_LATER, language: str = "English") -> List[str]:
    """Real users' messages from `path`: a text file with one message a line
    (lines starting with # are skipped), a JSON file of dialogues, or a folder
    of such files. From dialogues the user's turns are taken: those after the
    first (`later`, the default, since the simulated user's are replies), the
    first ones, or all. A dialogue with a turn marked as another language is
    left out."""
    path = Path(path)
    if path.is_file() and path.suffix != ".json":
        return [line.strip() for line in path.read_text(encoding="utf-8").splitlines()
                if line.strip() and not line.startswith("#")]
    out: List[str] = []
    for file in sorted(path.glob("*.json")) if path.is_dir() else [path]:
        for dialogue in _dialogues(json.loads(file.read_text(encoding="utf-8"))):
            said = [turn for turn in dialogue if turn.get("role") == "user"]
            if any(turn.get("language", language) != language for turn in said):
                continue
            texts = [turn.get("content") for turn in said if isinstance(turn.get("content"), str)]
            out += texts[1:] if turns == TURNS_LATER else texts[:1] if turns == TURNS_FIRST else texts
    return [text for text in out if text.strip()]


def simulated_messages(logs: Sequence[Any], every: bool = False) -> List[Dict[str, Any]]:
    """The user's messages in run records (`user.jsonl`), or in every such
    file below a folder. By default only what a model wrote in reply: an
    opening is the author's text and says nothing of how the model writes."""
    files: List[Path] = []
    for log in logs:
        path = Path(log)
        files += sorted(path.rglob("user.jsonl")) if path.is_dir() else [path]
    out = []
    for file in files:
        for line in file.read_text(encoding="utf-8").splitlines():
            record = json.loads(line) if line.strip() else {}
            text = record.get("text")
            if not text:
                continue
            opening = record.get("event") == "opening"
            written = record.get("event") == "turn" and record.get("type") == "message" \
                and record.get("source") == "roleplay"
            if written or (every and (opening or record.get("type") == "message")):
                out.append({"text": text, "kinds": ["opening"] if opening else record.get("kinds") or []})
    return out


def compare(simulated: Sequence[Dict[str, Any]], real: Sequence[str]) -> Dict[str, Any]:
    ours = [message["text"] for message in simulated]
    kinds: Dict[str, List[str]] = {}
    for message in simulated:
        kinds.setdefault("+".join(sorted(message["kinds"])) or "none", []).append(message["text"])
    return {
        "schema": "pale.user.realism/0.1",
        "real": features(real), "simulated": features(ours),
        "length_distance": length_distance(ours, real),
        "simulated_by_kind": {
            kind: {"messages": len(texts), "words, median": statistics.median(len(t.split()) for t in texts)}
            for kind, texts in sorted(kinds.items(), key=lambda item: -len(item[1]))},
    }


def render(result: Dict[str, Any]) -> str:
    real, ours = result["real"], result["simulated"]
    if not real.get("messages") or not ours.get("messages"):
        return f"nothing to compare: {real.get('messages', 0)} real and {ours.get('messages', 0)} simulated messages"
    width = max(len(name) for name in real)
    out = [f"{'':<{width}}  {'real':>10}  {'simulated':>10}  {'difference':>10}"]
    for name in real:
        a, b = real[name], ours[name]
        percent = name not in ("messages", "words, median", "words, middle half")
        mark = "%" if percent else ""
        gap = f"{b - a:+.1f}" if isinstance(a, (int, float)) and name != "messages" else ""
        out.append(f"{name:<{width}}  {str(a) + mark:>10}  {str(b) + mark:>10}  {gap:>10}")
    out += ["", f"length, distance from real (0 the same, 1 nothing shared): {result['length_distance']}",
            "", "the simulated messages by kind:"]
    total = ours["messages"]
    for kind, row in result["simulated_by_kind"].items():
        out.append(f"  {kind:<24} {row['messages']:>4} ({100 * row['messages'] / total:.0f}%), "
                   f"median {row['words, median']:g} words")
    out += ["", "These are features of the surface, and the real messages are a yardstick only as far as "
                "their setting is like this one."]
    return "\n".join(out)
