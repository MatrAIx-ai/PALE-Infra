"""Step 3 of a turn: put the decided acts into the user's own words.

Acts with fixed wording are used as written. For the rest a model writes the
message from the persona's style card, and deterministic checks reject output
that reads like an assistant rather than a person.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from pale_user.decide import Act
from pale_user.llm import LLM, LLMError
from pale_user.schema import Persona, Style

# Wording that marks a message as written by an assistant rather than a person
# texting their assistant. Matched case-insensitively.
AI_PHRASES = (
    "certainly",
    "absolutely",
    "i'd be happy to",
    "i would be happy to",
    "i appreciate",
    "thank you for",
    "thanks for letting me know",
    "please let me know",
    "let me know if",
    "feel free",
    "i hope this helps",
    "great question",
    "as an ai",
    "could you please",
    "would you kindly",
    "i understand",
    "that sounds great",
    "that would be great",
    "additionally",
    "furthermore",
    "to clarify",
)
_MARKDOWN = re.compile(r"(\*\*|__|^#{1,6}\s|^\s*[-*•]\s|`)", re.MULTILINE)
# One line that starts with a number ("40. That's what they said.") is a
# sentence; two or more are a numbered list.
_NUMBERED = re.compile(r"^\s*\d+[.)]\s", re.MULTILINE)
_GREETING = re.compile(r"^\s*(hi|hello|hey|dear|good (morning|afternoon|evening))\b[ ,!]", re.IGNORECASE)
_WORD = re.compile(r"\S+")
ECHO_WORDS = 6


def _words(text: str) -> List[str]:
    return [w.lower().strip(".,!?;:\"'()") for w in _WORD.findall(text)]


def style_violations(
    text: str, style: Style, points: int, agent_text: str = "", extra_words: int = 0
) -> List[str]:
    """Reasons a message does not read like this person. Empty means it passes.

    `extra_words` is room for wording the author fixed (a planned request),
    which is not held against the person's usual length.
    """
    problems: List[str] = []
    words = _words(text)
    limit = style.max_words * max(1, points) + extra_words
    if len(words) > limit:
        problems.append(f"too long: {len(words)} words, limit {limit}")
    if _MARKDOWN.search(text) or len(_NUMBERED.findall(text)) >= 2:
        problems.append("uses list or formatting marks")
    if _GREETING.search(text):
        problems.append("opens with a greeting")
    lowered = text.lower()
    for phrase in AI_PHRASES:
        if phrase in lowered:
            problems.append(f"assistant-style phrase: '{phrase}'")
    if agent_text:
        theirs = " ".join(_words(agent_text))
        for start in range(0, max(0, len(words) - ECHO_WORDS + 1)):
            window = " ".join(words[start : start + ECHO_WORDS])
            if window and window in theirs:
                problems.append("repeats the agent's wording")
                break
    return problems


_KEEP_DOT = re.compile(r"(\.\.|\b\w\.\w\.)$")


def _drop_full_stop(line: str) -> str:
    """Remove a sentence-ending full stop, but not "..." or the one in "p.m."."""
    if line.endswith(".") and not _KEEP_DOT.search(line):
        return line[:-1]
    return line


def apply_style(text: str, style: Style) -> str:
    """Deterministic surface edits. Applied to model output only."""
    text = text.strip()
    # Quotes around the whole message are the model's, not the person's.
    if len(text) >= 2 and text[0] == text[-1] == '"' and text.count('"') == 2:
        text = text[1:-1].strip()
    if style.capitalization == "lower":
        text = text.lower()
    if not style.end_punctuation:
        text = "\n".join(_drop_full_stop(line.rstrip()) for line in text.split("\n"))
    return text


@dataclass
class Rendered:
    text: str
    source: str  # fixed | llm | fallback
    violations: List[str] = field(default_factory=list)
    attempts: int = 0


_SYSTEM = """You write one text message from a specific person to their AI assistant. \
You are given who the person is, how they write, and the points the message must make. \
Write only the message text, with nothing before or after it."""


class Renderer:
    def __init__(self, llm: Optional[LLM] = None, max_attempts: int = 3) -> None:
        self.llm = llm
        self.max_attempts = max_attempts
        self.name = f"llm:{llm.name}" if llm else "fixed"

    def render(
        self,
        persona: Persona,
        acts: List[Act],
        transcript: List[Dict[str, str]],
        agent_text: str = "",
    ) -> Rendered:
        if all(act.say for act in acts):
            text = "\n".join(act.say for act in acts if act.say)
            return Rendered(text, "fixed", style_violations(text, persona.style, len(acts), agent_text))

        if self.llm is not None:
            feedback = ""
            attempts = 0
            for attempts in range(1, self.max_attempts + 1):
                try:
                    raw = self.llm.complete(_SYSTEM, self._prompt(persona, acts, transcript, agent_text, feedback))
                except LLMError:
                    break
                text = apply_style(raw, persona.style)
                problems = style_violations(text, persona.style, len(acts), agent_text)
                if not problems:
                    return Rendered(text, "llm", [], attempts)
                feedback = "Your previous attempt was rejected: " + "; ".join(problems) + "."
            fallback = self._fallback(persona, acts)
            fallback.attempts = attempts
            return fallback
        return self._fallback(persona, acts)

    def _fallback(self, persona: Persona, acts: List[Act]) -> Rendered:
        """No usable model output: use fixed wording where it exists and the
        fact's own text elsewhere. Correct in content, plain in style."""
        parts = [act.say if act.say else apply_style(act.content or "", persona.style) for act in acts]
        text = "\n".join(part for part in parts if part)
        return Rendered(text, "fallback", style_violations(text, persona.style, len(acts)))

    def _prompt(
        self,
        persona: Persona,
        acts: List[Act],
        transcript: List[Dict[str, str]],
        agent_text: str,
        feedback: str,
    ) -> str:
        style = persona.style
        lines = [
            f"The person: {persona.name}. {persona.summary}",
            "",
            "How they write to their assistant:",
            f"- At most {style.max_words * max(1, len(acts))} words. Shorter is better.",
            f"- Capitalization: {'all lowercase' if style.capitalization == 'lower' else 'normal sentences'}.",
            f"- {'Ends sentences with punctuation' if style.end_punctuation else 'No full stop at the end'}.",
        ]
        if style.notes:
            lines.append(f"- {style.notes}")
        lines += ["", "Messages this person has written before:"]
        lines += [f"- {example}" for example in style.examples]
        lines += ["", "Recent conversation, oldest first:"]
        lines += [f"{turn['role']}: {turn['text']}" for turn in transcript[-6:]] or ["(start)"]
        if agent_text:
            lines += ["", "The assistant just said:", agent_text]
        lines += ["", "The message must make exactly these points, in this order, and no others:"]
        for act in acts:
            if act.say:
                lines.append(f'- Say this as written: "{act.say}"')
            else:
                lines.append(f"- Tell the assistant: {act.content}")
        lines += [
            "",
            "Rules:",
            "- Do not add any fact, preference or request that is not in the points above.",
            "- Do not greet, thank, apologize or sign off.",
            "- Do not repeat what the assistant said back to it.",
            "- No lists, no formatting marks.",
        ]
        if feedback:
            lines += ["", feedback]
        return "\n".join(lines)
