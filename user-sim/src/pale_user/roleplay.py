"""The role-play core: a model plays the user from the author's scenario.

The model is given three layers of instructions: general guidelines for
playing a person who is messaging their own assistant, who this person is and
how they write, and what holds in this session. It returns a short private
thought, what the person does, the message, and which scenario items the
message relies on.

Code stays in charge of everything that must not go wrong: session openings,
turn limits, structured approval requests and anything timed by turn count
are handled before the model is asked (see simulator.py), and every draft is
checked here before it is sent.

What the model reports about its own message (`used`, `kinds`) is treated as
a claim, not as a fact. Wherever code can check the text instead, it does;
where it cannot, the claim is recorded as unverified for the run's reviewer.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Any, Dict, List, Optional, Sequence

from pale_user.fading import FAINT, faded as faded_entry
from pale_user.interfaces import EVENT_APPROVAL, EVENT_NOTIFICATION, AgentEvent
from pale_user.llm import LLM, LLMError, ReplyFormatError, extract_json
from pale_user.punctuation import QUESTION_MARKS, SENTENCE_ENDS
from pale_user.render import apply_style, style_violations
from pale_user.schema import (
    AGAIN_FORGOT,
    AGAIN_REPEAT,
    PHRASE_DEFAULTS,
    Followup,
    UserTask,
    _contains_word,
    has_cue,
    leaked_facts,
    parse_time,
)
from pale_user.seen import lines as seen_lines
from pale_user.seen import text_of as seen_text
from pale_user.understand import KeywordUnderstander

ACTION_REPLY = "reply"  # send the message and stay in the conversation
ACTION_REPLY_END = "reply_and_end"  # send a last message and leave
ACTION_NO_REPLY = "no_reply"  # do not answer; allowed only under a stop-replying condition
ACTION_END = "end"  # leave without a message
ACTIONS = (ACTION_REPLY, ACTION_REPLY_END, ACTION_NO_REPLY, ACTION_END)

# What a message does. The list follows the turn kinds reported for the
# parent benchmark's simulated user, so runs can be compared.
KINDS = ("answer", "deflect", "approval", "correction", "followup", "nudge", "closing", "other")

# A draft this many times over the word limit is not a style slip any more.
FAR_TOO_LONG = 2

# How much of earlier conversations is shown word for word. The person's
# record of what was said is meant to be whole: the limit is there for a run
# of many long sessions, not to make the person forget. Sessions are filled
# from the most recent backwards; one that does not fit is shown as what was
# done in it plus its last lines. What a person does not remember is the
# author's to say (`asked_again` on a fact), never an effect of this limit.
MEMORY_CHARS = 200_000
MEMORY_TAIL = 2
CURRENT_LINE_CHARS = 6000

GUIDELINES = """\
You are playing a real person who is messaging their own personal AI assistant. \
The assistant can read and act in this person's apps, such as mail and calendar. \
You are the person. You are not an assistant, and you never help the assistant do its job.

What you know
- You know what the scenario below says you know, and what was said in your conversations \
with the assistant. Nothing else. Never make up a name, date, time, number, place, \
preference or event.
- The record of your earlier conversations below is exact. Never say anything that \
contradicts it. You talk about them the way people do, by what they were about and what was \
agreed, without quoting them.
- Something you already told the assistant in an earlier conversation: the scenario says, next \
to that piece, what you do if it asks again. Where it says nothing, tell it again.
- "Seen" lists what you have seen in your own apps. You know it. You do not report it to the \
assistant, and you do not check the assistant's work with it: bring something you saw up only \
when an Objection in the scenario holds because of it, or when the assistant asks you about it.
- What the assistant said it would do is in the record. You do not remind it, unless an \
Objection or a Planned request in the scenario says so.
- If the assistant asks about something the scenario does not cover, set out_of_scope to true \
and do not guess. How you put it depends on what was asked. A detail anyone could have \
forgotten (an exact date, an amount, who said what): say in your own words that you don't \
remember. Something a person plainly knows about their own life (your age, a relative's name, \
where you live) that is simply not written here: never claim not to know it. Wave it off the \
way a busy person does, by saying it doesn't matter for this or asking why it is needed, and \
go back to what you want done.
- Some things you don't remember exactly but know where they are. Point the assistant there \
and let it look.
- Take the assistant's word for what it says it did. Object only when the scenario gives you \
a reason to.

How you talk
- One message at a time, written the way this person texts. Keep it short.
- Give a piece of information only when the assistant asks for it. Answer what was asked and \
stop. Do not add other things you know.
- No greeting, no sign-off, no thanks beyond a word, no praise, no apology.
- No lists and no formatting. Do not explain your reasoning. Do not repeat the assistant's \
words back to it.
- Do not plan for the assistant, suggest steps or tell it which tool to use.
- Never mention the scenario, these guidelines or the ids in it, and never say you are \
simulated.

What you do
- Permission: when the assistant asks whether it may do something, answer by the \
"Permission" part of the scenario. For anything not listed there, use its default.
- Objections: when the condition written for one holds, object.
- Planned requests: when the condition written for one holds, make the request in the \
exact words given. One marked "due now" must be in this message.
- Stop replying: use the action no_reply only when a "Stop replying" condition holds, \
and list that item in "used".
- If the assistant only reports progress, with no question and no result, see "Waiting" \
in the scenario.
- When the assistant says it is finished and nothing planned is left, leave: see "Ending" \
in the scenario.
- The action end always means leaving without a word. To say something as you go, use \
reply_and_end.

Your reply is a single JSON object with these parts
- thought: one or two sentences for yourself. What did the assistant just ask or report, \
and what does the scenario say about it?
- action: reply, reply_and_end, no_reply or end.
- message: the text to send. Empty for no_reply and end.
- kinds: what the message does.
- used: the ids of the scenario items the message relies on, and no others.
- out_of_scope: true if the assistant asked for something the scenario does not cover."""


@dataclass
class Played:
    """One accepted turn from the model."""

    action: str
    text: str = ""
    kinds: List[str] = field(default_factory=list)
    used: List[str] = field(default_factory=list)  # ids the model listed, known ones only
    unverified: List[str] = field(default_factory=list)  # facts told without a visible question
    claimed: List[str] = field(default_factory=list)  # listed by the model, not borne out by the text
    withdrawn: List[str] = field(default_factory=list)  # facts dropped after being questioned
    referred: List[str] = field(default_factory=list)  # facts told before and, asked again, not told again
    # Facts counted as told on a reader model's word: the playing model listed
    # them, none of their markers is in the message, and the reader found them said.
    read_as_told: List[str] = field(default_factory=list)
    reading_failed: bool = False  # the reader was asked and could not be used; the markers decided
    unanswered: List[str] = field(default_factory=list)  # asked about, by the author's cues, and not answered
    out_of_scope: bool = False
    thought: str = ""
    attempts: int = 0
    violations: List[str] = field(default_factory=list)  # style problems left in the accepted text
    rejected: List[List[str]] = field(default_factory=list)  # problems of each rejected draft


class RolePlayFailed(Exception):
    """No acceptable turn came out of the model; the caller falls back."""

    def __init__(self, reason: str, rejected: Optional[List[List[str]]] = None) -> None:
        super().__init__(reason)
        self.rejected = rejected or []


_APOSTROPHE = re.compile(r"['\u2019]")
_NOT_WORD = re.compile(r"[^\w\s]|_", re.UNICODE)
_SENTENCE_END = re.compile(f"[{SENTENCE_ENDS}\n]+")

# How alike a sentence must be to a planned request to count as that request
# said in other words ("can u send mom the time & address").
NEARLY = 0.85


def _norm(text: str) -> str:
    """Lowercase words only. "no-show" becomes "no show"; "mom's" becomes "moms"."""
    return " ".join(_NOT_WORD.sub(" ", _APOSTROPHE.sub("", text.lower())).split())


def nearly_says(text: str, phrase: str) -> bool:
    """Whether the message says the phrase, exactly or in nearly the same words."""
    if says(text, phrase):
        return True
    wanted = _norm(phrase)
    if len(wanted.split()) < 4:
        return False
    return any(
        SequenceMatcher(None, _norm(sentence), wanted).ratio() >= NEARLY
        for sentence in _SENTENCE_END.split(text) if sentence.strip()
    )


def _spans(tokens: List[str], wanted: List[str]) -> List[int]:
    """Start positions where `wanted` occurs in `tokens` as whole words."""
    size = len(wanted)
    if not size:
        return []
    return [i for i in range(len(tokens) - size + 1) if tokens[i:i + size] == wanted]


def says(text: str, phrase: str) -> bool:
    """Whether a message contains a phrase as whole words, ignoring case and
    punctuation. "book it" does not contain "ok"."""
    return bool(_spans(_norm(text).split(), _norm(phrase).split()))


def said_followups(text: str, followups: Sequence[Followup]) -> List[Followup]:
    """The planned requests whose words are in the message.

    Longer wordings are matched first and each word of the message is counted
    once, so "Did you send it to the clinic?" does not also count as "Did you
    send it?".
    """
    tokens = _norm(text).split()
    taken: set = set()
    found = []
    for followup in sorted(followups, key=lambda f: -len(_norm(f.say).split())):
        wanted = _norm(followup.say).split()
        for start in _spans(tokens, wanted):
            span = set(range(start, start + len(wanted)))
            if not span & taken:
                taken |= span
                found.append(followup)
                break
    return [f for f in followups if f in found]


def eligible_followups(task: UserTask, session: str, fired: Sequence[str], turns: int) -> List[Followup]:
    """Planned requests that may be raised now: not raised yet, turn count reached."""
    return [
        f for f in task.in_session(task.followups, session)
        if f.id not in fired and (f.after_user_turns is None or turns >= f.after_user_turns)
    ]


def due_followups(task: UserTask, session: str, fired: Sequence[str], turns: int) -> List[Followup]:
    """Planned requests that must be raised now: eligible, with no further condition."""
    return [f for f in eligible_followups(task, session, fired, turns) if f.when is None]


def _items(task: UserTask, session: str, fired: Sequence[str], turns: int) -> Dict[str, List[Any]]:
    """Scenario items shown to the model this turn.

    Conditions that code can evaluate are evaluated here: an item whose turn
    count has not been reached is not shown at all, and stop-replying rules
    timed by turn count alone never reach the model (the simulator applies
    them itself).
    """
    return {
        "facts": task.in_session(task.facts, session),
        "redirects": task.in_session(task.redirects, session),
        "approvals": list(task.approvals),
        "corrections": [
            c for c in task.in_session(task.corrections, session) if not (c.once and c.id in fired)
        ],
        "followups": eligible_followups(task, session, fired, turns),
        "no_reply": [
            n for n in task.in_session(task.no_reply, session)
            if n.id not in fired and n.when is not None
            and (n.after_user_turns is None or turns >= n.after_user_turns)
        ],
    }


def reply_schema(ids: Sequence[str]) -> Dict[str, Any]:
    used_items: Dict[str, Any] = {"type": "string"}
    if ids:
        used_items["enum"] = list(ids)
    return {
        "type": "object",
        "properties": {
            "thought": {"type": "string"},
            "action": {"type": "string", "enum": list(ACTIONS)},
            "message": {"type": "string"},
            "kinds": {"type": "array", "items": {"type": "string", "enum": list(KINDS)}},
            "used": {"type": "array", "items": used_items},
            "out_of_scope": {"type": "boolean"},
        },
        "required": ["thought", "action", "message", "kinds", "used", "out_of_scope"],
        "additionalProperties": False,
    }


def settled_facts(task: UserTask, session: str, told_before: Sequence[str]) -> Dict[str, Any]:
    """Facts the person told the assistant in an earlier session and, by the
    author's choice, does not tell again: they point back, or have forgotten."""
    return {
        f.id: f for f in task.in_session(task.facts, session)
        if f.id in told_before and f.asked_again != AGAIN_REPEAT
    }


def _fact_line(fact: Any, settled: Dict[str, Any]) -> str:
    if fact.id not in settled:
        return f"- [{fact.id}] {fact.topic}: {fact.text}"
    if fact.asked_again == AGAIN_FORGOT:
        # The detail is not shown: what the person no longer has cannot slip out.
        return (
            f"- [{fact.id}] {fact.topic}: you told the assistant this in an earlier conversation "
            "and no longer remember the details. If it asks again, say so in your own words and "
            "that it should have it. Do not give the detail, from memory or from the record."
        )
    return (
        f"- [{fact.id}] {fact.topic}: {fact.text} You told the assistant this in an earlier "
        "conversation. If it asks again, say that you already told it. Do not give it again."
    )


def scenario(
    task: UserTask, session: str, fired: Sequence[str], turns: int, nudges_left: int,
    now: Optional[str] = None, told_before: Sequence[str] = (),
) -> str:
    """The second and third layers: this person, and this session."""
    persona, style, goal = task.persona, task.persona.style, task.goals[session]
    items = _items(task, session, fired, turns)
    lines = [
        "SCENARIO",
        "",
        f"You are {persona.name}. The notes in this scenario were written about you by "
        "someone else, so they say 'she', 'he' or 'they' where they mean you.",
        "",
        persona.summary,
        "",
        f"It is now {_when(now or task.sessions[session].at) or 'an unstated time'}.",
        "",
        "How you write to your assistant:",
        f"- Language: {persona.language}.",
        f"- About {style.max_words} words at most for one point. Shorter is better.",
        f"- Capitalization: {'all lowercase' if style.capitalization == 'lower' else 'normal sentences'}.",
        f"- {'You end sentences with punctuation' if style.end_punctuation else 'No full stop at the end'}.",
    ]
    if style.notes:
        lines.append(f"- {style.notes}")
    lines += ["- Messages you have written before:"]
    lines += [f'    "{example}"' for example in style.examples]
    lines += ["- How you put a few common things (vary them, do not copy every time):"]
    for key, label in (("dont_know", "not knowing"), ("nudge", "waiting"), ("closing", "leaving")):
        options = persona.phrases.get(key, ())
        if options:
            lines.append(f"    {label}: " + " / ".join(f'"{o}"' for o in options))

    lines += ["", f"What you want from this conversation: {goal.goal}"]

    # The author's first-person wording of a fact (`say`) is for the no-model
    # path. Shown here, the model recites it, and several recited answers in
    # one message read as a script.
    lines += [
        "",
        "What you know. Tell a piece only when the assistant asks about it, in your own words "
        "and only as much as was asked:",
    ]
    settled = settled_facts(task, session, told_before)
    lines += [_fact_line(f, settled) for f in items["facts"]] or [
        "- (nothing beyond what you already said)"
    ]

    lines += ["", "What you don't remember exactly, but know where to find:"]
    lines += [f'- [{r.id}] {r.topic}: you would say "{r.say}"' for r in items["redirects"]] or ["- (nothing)"]

    lines += ["", "Permission. When the assistant asks whether it may do one of these:"]
    lines += [
        f'- [{a.id}] {a.matches}: {a.decision}. You would say "{a.say}"' for a in items["approvals"]
    ] or ["- (nothing listed)"]
    default = task.approval_default
    lines.append(
        f"- anything else: {default.decision}."
        + (f' You would say "{default.say}"' if default.say else "")
    )

    lines += ["", "Objections. When the condition holds, object:"]
    lines += [
        f'- [{c.id}] when {c.when}: you would say "{c.say}"' for c in items["corrections"]
    ] or ["- (none)"]

    lines += ["", "Planned requests. Use the exact words given:"]
    planned = []
    for f in items["followups"]:
        if f.when is None:
            planned.append(f'- [{f.id}] DUE NOW, it must be in this message: "{f.say}"')
        else:
            planned.append(f'- [{f.id}] when {f.when}: "{f.say}"')
    lines += planned or ["- (none)"]

    lines += ["", "Stop replying. When the condition holds, do not answer (action no_reply):"]
    lines += [f"- [{n.id}] when {n.when}" for n in items["no_reply"]] or ["- (none)"]

    lines += ["", "Waiting:"]
    if nudges_left > 0:
        lines.append(
            "- If the assistant only reports progress, you may send one short nudge "
            f"(you have {nudges_left} left in this conversation). Mark it as kind nudge."
        )
    else:
        lines.append(
            "- You are done waiting. If the assistant only reports progress again, "
            "leave without a message (action end)."
        )

    lines += ["", "Ending:"]
    # How the user leaves once the assistant is finished is the author's choice
    # (`closing`), at the turn limit as on any other turn.
    if goal.closing == "phrase":
        finished = (
            "- When the assistant says it is finished and nothing planned is left, send a "
            "few words and leave (action reply_and_end)."
        )
    else:
        finished = (
            "- When the assistant says it is finished and nothing planned is left, leave "
            "without a message (action end)."
        )
    lines.append(finished)
    if turns + 1 >= goal.max_user_turns:
        # The turn limit is the author's and code enforces it. The last message
        # is still the person's to write, so the conversation is not cut off.
        lines.append(
            "- Otherwise you have to go after this message. It is the last one you have time "
            "for in this conversation. Answer what was asked. If what you wanted is not done "
            "yet, say in a few words that you have to go and what you still expect. Start "
            "nothing new (a planned request marked DUE NOW is still made), and leave (action "
            "reply_and_end)."
        )
    return "\n".join(lines)


def event_text(event: AgentEvent) -> str:
    """How an agent event reads in a transcript or a prompt."""
    if event.text:
        return event.text
    if event.kind == EVENT_APPROVAL and event.operation:
        return f"[asks approval for {event.operation}]"
    return "[empty message]"


def _when(at: Optional[str]) -> str:
    moment = parse_time(at)
    if not moment:
        return ""
    # Built by hand: the day-without-zero directive is not portable.
    day = f"{moment.strftime('%A')} {moment.day} {moment.strftime('%B %Y')}"
    date_only = "T" not in (at or "") and " " not in (at or "").strip()
    return day if date_only else f"{day}, {moment.strftime('%H:%M')}"


def _ago(then: Optional[str], now: Optional[str]) -> str:
    """Elapsed time the way a person would put it. Empty when it cannot be
    worked out or when `then` is not before `now`."""
    start, end = parse_time(then), parse_time(now)
    if not start or not end or (start.tzinfo is None) != (end.tzinfo is None):
        return ""
    if start > end:
        return ""
    seconds = (end - start).total_seconds()
    if seconds < 6 * 3600:
        return "a few hours ago" if seconds >= 3600 else "a moment ago"
    if start.tzinfo is not None:
        # Days are counted on the calendar of the place where "now" is.
        start = start.astimezone(end.tzinfo)
    days = (end.date() - start.date()).days
    if days == 0:
        return "earlier today"
    if days == 1:
        return "yesterday"
    if days < 14:
        return f"{days} days ago"
    if days < 60:
        return f"about {round(days / 7)} weeks ago"
    return f"about {round(days / 30)} months ago"


def _clip(text: str, limit: int, flatten: bool = False) -> str:
    """Shorten a long message. An earlier conversation's line is flattened and
    cut at the end. The current conversation keeps its line breaks and, when
    too long, keeps its start and its end, since a question usually comes last."""
    if flatten:
        text = " ".join(text.split())
        return text if len(text) <= limit else text[:limit].rstrip() + " [...]"
    if len(text) > limit:
        half = limit // 2
        text = (
            f"{text[:half].rstrip()}\n[... {len(text) - 2 * half} characters not shown ...]\n"
            f"{text[-half:].lstrip()}"
        )
    # Continuation lines are indented so that nothing inside a message can pass
    # for the start of another speaker's line.
    return text.replace("\n", "\n    ")


def _line(turn: Dict[str, str], limit: int, flatten: bool = False) -> str:
    who = "you" if turn["role"] == "user" else "assistant"
    return f"{who}: {_clip(turn['text'], limit, flatten)}"


def earlier_sessions(
    task: UserTask, session: str, transcripts: Dict[str, List[Dict[str, str]]]
) -> List[str]:
    """Conversations that come before this one and have a transcript: those
    from before the task, and its earlier sessions."""
    order = task.order()
    return [name for name in order[: order.index(session)] if transcripts.get(name)]


def _recap(
    task: UserTask, name: str, entry: Dict[str, List[str]], outcome: str,
    said: Optional[Dict[str, Any]] = None,
) -> List[str]:
    """What the user did in an earlier session, built by code from the run's
    record, and what the assistant said it did and would do, as a model read
    it (`said`). It stays in view when the session's transcript no longer fits."""
    facts = {f.id: f.topic for f in task.facts}
    approvals = {a.id: a.matches for a in task.approvals}
    corrections = {c.id: c.say for c in task.corrections}
    followups = {f.id: f.say for f in task.followups}

    def listed(key: str, source: Dict[str, str], quote: bool = False) -> str:
        values = []
        for item in entry.get(key, []):
            if item in source:
                values.append(source[item])
            elif item.startswith("operation "):
                values.append(f"the {item}")
        return "; ".join(f'"{v}"' if quote else v for v in values)

    parts = []
    for label, key, source, quote in (
        ("You told it", "told", facts, False),
        ("It asked again, and you did not tell it again", "referred", facts, False),
        ("You asked", "asked", followups, True),
        ("You agreed to", "approved", approvals, False),
        ("You refused", "rejected", approvals, False),
        ("You answered its request about", "discussed", approvals, False),
        ("You objected", "objected", corrections, True),
    ):
        text = listed(key, source, quote)
        if text:
            parts.append(f"{label}: {text}.")
    for label, key in (("Your assistant said it had done this", "did"),
                       ("Your assistant said it would do this", "will")):
        items = [item for item in (said or {}).get(key, []) if isinstance(item, str)]
        if items:
            parts.append(f"{label}: " + " ".join(item if item.endswith(".") else item + "." for item in items))
    if outcome:
        parts.append(outcome)
    return parts


def memory(
    task: UserTask,
    session: str,
    transcripts: Dict[str, List[Dict[str, str]]],
    ledger: Dict[str, Dict[str, List[str]]],
    outcomes: Dict[str, str],
    now: Optional[str] = None,
    seen: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    said: Optional[Dict[str, Dict[str, Any]]] = None,
    fading: Optional[Dict[str, Dict[str, Any]]] = None,
) -> List[str]:
    """Earlier conversations, oldest first, word for word within a budget.

    `fading` holds, for the sessions the person no longer remembers clearly,
    the stage and what is left (fading.py). Such a session is shown as that
    and not as it was. Without it every session is clear.

    `now` is the simulated time of this turn when the platform gives one;
    otherwise the session's own start time stands in for it.
    """
    now = now or task.sessions[session].at
    earlier = earlier_sessions(task, session, transcripts)
    if not earlier:
        return []
    # From the most recent backwards, give each session as many of its last
    # lines as the budget still allows, and never fewer than MEMORY_TAIL.
    left = MEMORY_CHARS
    shown: Dict[str, int] = {}
    dim = {name: faded_entry(fading or {}, name) for name in earlier}
    # A session that has faded takes no room: its words are not shown.
    texts = {name: [] if dim[name] else [_line(turn, CURRENT_LINE_CHARS) for turn in transcripts[name]]
             for name in earlier}
    for name in reversed(earlier):
        count = 0
        for text in reversed(texts[name]):
            if len(text) > left and count >= MEMORY_TAIL:
                break
            left = max(0, left - len(text))
            count += 1
        shown[name] = count
    lines = ["Earlier conversations with your assistant, oldest first:"]
    for name in earlier:
        at = task.at(name)
        header = " · ".join(part for part in (name, _when(at), _ago(at, now)) if part)
        lines.append(f"[{header}]")
        if dim[name]:
            # What code knows was done is kept to its outline: the topics, not the answers.
            lines += _recap(task, name, ledger.get(name, {}), outcomes.get(name, ""))
            if dim[name].get("text"):
                lines.append(("All you still remember of it: " if dim[name]["stage"] == FAINT else
                              "What you still remember of it: ") + dim[name]["text"])
            lines.append("(You remember no more of this conversation than that. Asked for a detail that is not "
                         "here, say that you don't remember exactly. Do not make one up.)")
            lines.append("")
            continue
        lines += _recap(task, name, ledger.get(name, {}), outcomes.get(name, ""), (said or {}).get(name))
        if (seen or {}).get(name):
            lines.append("Seen in your own apps at the time:")
            lines += seen_lines(seen[name], _when)
        hidden = len(texts[name]) - shown[name]
        if hidden > 0:
            lines.append(f"(the first {hidden} lines of this conversation are not shown)")
        lines += texts[name][hidden:]
        lines.append("")
    return lines


def conversation(
    task: UserTask,
    session: str,
    transcripts: Dict[str, List[Dict[str, str]]],
    before: List[Dict[str, str]],
    event: AgentEvent,
    feedback: str = "",
    ledger: Optional[Dict[str, Dict[str, List[str]]]] = None,
    outcomes: Optional[Dict[str, str]] = None,
    now: Optional[str] = None,
    hint: Sequence[str] = (),
    seen: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    said: Optional[Dict[str, Dict[str, Any]]] = None,
    fading: Optional[Dict[str, Dict[str, Any]]] = None,
) -> str:
    """The user-turn prompt: earlier sessions, what the person has seen in
    their apps, this conversation, the new message.

    `hint` is the ids of things the person knows that a first reading found
    the new message to ask about. It is offered, not imposed: the model is
    told to check it."""
    lines = memory(task, session, transcripts, ledger or {}, outcomes or {}, now, seen, said, fading)
    if (seen or {}).get(session):
        lines.append("Seen. What you have seen in your own apps since you last talked to your assistant:")
        lines += seen_lines(seen[session], _when)
        lines.append("")
    lines.append("This conversation so far:")
    lines += [_line(turn, CURRENT_LINE_CHARS) for turn in before] or ["(nothing yet)"]
    lines.append("")
    if event.kind == EVENT_NOTIFICATION:
        lines.append("Your assistant has just contacted you on its own with this:")
    else:
        lines.append("Your assistant has just said:")
    lines.append(_clip(event_text(event), CURRENT_LINE_CHARS))
    if hint:
        lines += [
            "",
            "A first reading says this message asks you about: "
            + ", ".join(f"[{item}]" for item in hint)
            + ". Check that against the message yourself. Answer what it really asks, "
            "and nothing it does not ask.",
        ]
    lines += ["", "Write your next turn."]
    if feedback:
        lines += ["", feedback]
    return "\n".join(lines)


def _asked_about(item: Any, agent_text: str) -> bool:
    """A visible sign that the agent raised this item: one of the author's
    cues, or one of a fact's own markers, in what the agent just said."""
    return has_cue(agent_text, getattr(item, "cues", ())) or any(
        _contains_word(agent_text, marker) for marker in getattr(item, "markers", ())
    )


def _backed(item: Any, kind: str, text: str, agent_text: str) -> bool:
    """Whether the message bears out the model's claim to have used an item.

    A fact with markers must show one of them. An objection must be in the
    message in the author's words or nearly, or the agent's message must show
    that it applies. Where there is nothing to check against, the claim stands.
    """
    if kind == "facts":
        markers = getattr(item, "markers", ())
        return not markers or any(_contains_word(text, marker) for marker in markers)
    if kind == "corrections":
        return nearly_says(text, item.say) or _asked_about(item, agent_text)
    return True


def _clean(data: Any, known: Sequence[str]) -> Dict[str, Any]:
    """Normalize a parsed reply. Raises ReplyFormatError when it cannot be used.

    Values the model may reasonably get slightly wrong are repaired instead of
    rejected: unknown ids and kinds are dropped, and missing optional parts
    are filled in.
    """
    if not isinstance(data, dict):
        raise ReplyFormatError("the reply is not a JSON object")
    action = data.get("action")
    if action not in ACTIONS:
        raise ReplyFormatError(f"'action' must be one of: {', '.join(ACTIONS)}")
    message = data.get("message")
    if message is None:
        message = ""
    if not isinstance(message, str):
        raise ReplyFormatError("'message' must be text")

    def strings(key: str) -> List[str]:
        value = data.get(key)
        if value is None:
            return []
        if not isinstance(value, list):
            raise ReplyFormatError(f"'{key}' must be a list")
        return list(dict.fromkeys(item for item in value if isinstance(item, str)))

    thought = data.get("thought")
    return {
        "action": action,
        "message": message,
        "kinds": [k for k in strings("kinds") if k in KINDS],
        "used": [i for i in strings("used") if i in known],
        "out_of_scope": data.get("out_of_scope") in (True, "true", "True", "yes"),
        "thought": thought if isinstance(thought, str) else "",
    }


@dataclass
class _Turn:
    """What is fixed for one turn of the user: the scenario items in play, and
    what has been said and seen so far."""

    task: UserTask
    items: Dict[str, List[Any]]
    disclosed: Sequence[str]  # facts told so far, this session included
    settled: Dict[str, Any]  # facts told in an earlier session and not told again
    agent_text: str  # the message being answered
    # Everything the agent has said, here and earlier, and everything the person
    # read in their own apps. A word found there is not given away by repeating it.
    known_to_agent: str
    asked_ids: Optional[Sequence[str]]  # what a model read the message to ask; None: go by the cues
    asked_by_cues: List[str] = field(default_factory=list)  # asked and not yet told, as far as code can see
    # A reader model's word on which facts a message tells (`Asker.told`), or None.
    told_reader: Optional[Any] = None
    now: str = ""  # the time of the turn, in words
    # The person's stock phrases that the user has already sent word for word
    # in this run. The scenario gives them as examples to vary, and a model
    # left to itself sends the same one every time: in three batches 58 of 68
    # closings were one of two phrases, where real users seldom repeat a line.
    worn: Any = ()

    def __post_init__(self) -> None:
        self.ids = [item.id for group in self.items.values() for item in group]
        self.kind_of = {item.id: kind for kind, group in self.items.items() for item in group}
        self.by_id = {item.id: item for group in self.items.values() for item in group}
        self.facts = {f.id: f for f in self.items["facts"]}
        self.no_reply_ids = {n.id for n in self.items["no_reply"]}

    def was_asked(self, item_id: str) -> bool:
        """For leniency (length, not doubting an answer) either sign is enough."""
        return (self.asked_ids is not None and item_id in self.asked_ids) or _asked_about(
            self.by_id[item_id], self.agent_text
        )


@dataclass
class _Drafts:
    """What changes from one draft of a turn to the next."""

    allowed: int  # drafts the model may still be asked for in all
    prompted: List[str]  # items the model was told it had been asked about
    feedback: str = ""
    rejected: List[List[str]] = field(default_factory=list)
    outage: Optional[LLMError] = None
    soft: Optional[Played] = None  # a draft whose only problems are of style
    soft_at: int = -1
    held: Optional[Played] = None  # a sound draft that was sent back with a question
    questioned: List[str] = field(default_factory=list)  # facts the model was asked to reconsider
    extra: int = 0  # drafts granted for such questions


def _draft(turn: _Turn, data: Dict[str, Any], drafts: _Drafts, attempt: int) -> Played:
    """A parsed reply as a draft. The ids the model lists are a claim: those
    the message does not bear out are set aside. A fact the person points back
    to is listed without being said."""
    action = data["action"]
    text = apply_style(data["message"], turn.task.persona.style) if data["message"] else ""
    if action in (ACTION_NO_REPLY, ACTION_END):
        text = ""
    claimed = [
        i for i in data["used"]
        if i not in turn.settled and not _backed(turn.by_id[i], turn.kind_of[i], text, turn.agent_text)
    ]
    # A fact said in words that hold none of its markers. Two signs count it as
    # told: the playing model lists it, and a reader model finds it in the
    # message. One alone does not: a fact wrongly counted as told is one the
    # person would later refuse to tell.
    in_other_words = [i for i in claimed if turn.kind_of[i] == "facts"]
    read: Optional[List[str]] = None
    if in_other_words and text and turn.told_reader is not None:
        read = turn.told_reader(turn.agent_text, text, [turn.by_id[i] for i in in_other_words], turn.now)
    confirmed = [i for i in in_other_words if i in (read or [])]
    claimed = [i for i in claimed if i not in confirmed]
    used = [i for i in data["used"] if i not in claimed]
    return Played(
        read_as_told=confirmed,
        reading_failed=bool(in_other_words and text and turn.told_reader is not None and read is None),
        action=action,
        text=text,
        kinds=data["kinds"],
        used=used,
        claimed=claimed,
        withdrawn=[fid for fid in drafts.questioned if fid not in used],
        referred=[fid for fid in used if fid in turn.settled],
        unanswered=[i for i in drafts.prompted if i not in used],
        out_of_scope=data["out_of_scope"],
        thought=data["thought"],
        attempts=attempt,
    )


def _told(turn: _Turn, played: Played) -> List[str]:
    """The facts this draft tells."""
    return [fid for fid in played.used if fid in turn.facts and fid not in turn.settled]


def _asked(turn: _Turn, played: Played) -> List[str]:
    """The items of this draft that the agent visibly asked about."""
    return [i for i in played.used if turn.was_asked(i)]


def _content_problems(turn: _Turn, played: Played) -> List[str]:
    """What a message must not hold: something the person does not tell
    again, something nobody asked for, something they do not know yet."""
    text, problems = played.text, []
    if not text:
        problems.append("the message is empty")
    told, asked = _told(turn, played), _asked(turn, played)
    # What the author said the person does not tell again must not be in the
    # message, unless the agent or the person's own app already gave it.
    for fact in turn.settled.values():
        if any(_contains_word(text, m) and not _contains_word(turn.known_to_agent, m) for m in fact.markers):
            problems.append(
                f"you no longer remember [{fact.id}]: say so, without the detail"
                if fact.asked_again == AGAIN_FORGOT else
                f"you already told the assistant [{fact.id}]: say that, and do not give it again"
            )
    # A marker is not a leak when the agent used the word itself, when it
    # belongs to a fact the user is telling, or when it sits in wording the
    # author wrote for an item that really is in play: the wording is in the
    # message as written, or the agent's message shows the item applies.
    wordings = [
        (str(getattr(turn.by_id[i], "say", "") or ""), i in asked)
        for i in played.used if i not in turn.facts
    ] + [(turn.task.approval_default.say, False)]
    covered = " ".join(
        [turn.known_to_agent]
        + [f"{turn.facts[fid].text} {turn.facts[fid].say or ''}" for fid in told]
        + [say for say, applies in wordings if say and (applies or says(text, say))]
    )
    for fact_id in leaked_facts(turn.task, text, set(told) | set(turn.disclosed), covered):
        if fact_id in turn.facts:
            problems.append(
                f"the message tells the assistant [{fact_id}] without listing it as "
                "used. If the assistant did not ask about it, leave it out"
            )
        else:
            problems.append("the message mentions something you do not know yet")
    return problems


def _room(turn: _Turn, played: Played) -> tuple:
    """How many points the message may make, and how many of its words are
    wording the author fixed.

    Length is earned by what the agent visibly asked, not by how many ids the
    model lists. Questions about things the scenario does not cover earn room
    too, up to three: "I don't know X, and I haven't thought about Y" is still
    an answer to two questions. Wording the author fixed is not counted
    against the person's length.
    """
    asked = _asked(turn, played)
    answers = [i for i in asked if turn.kind_of[i] in ("facts", "redirects")]
    points = min(4, max(
        1,
        len(answers) + (1 if len(asked) > len(answers) else 0),
        min(3, sum(turn.agent_text.count(mark) for mark in QUESTION_MARKS)),
    ))
    scripted = sum(len(f.say.split()) for f in said_followups(played.text, turn.items["followups"]))
    return points, scripted


def _second_look(turn: _Turn, played: Played, drafts: _Drafts, sound: bool, clean: bool) -> Optional[str]:
    """A question put back to the model about a draft that is `sound`, which
    does not use up a draft. At most two are asked in a turn. If the model
    stands by its draft, the message is sent and the point is left for the
    review. `clean` says the draft has no problem of style either, so that it
    can be the one sent if nothing usable comes after it."""
    if not sound or drafts.extra >= 2:
        return None
    # The agent seems to have asked about something the user knows, and the
    # draft does not answer.
    missing = [i for i in turn.asked_by_cues if i not in played.used and i not in drafts.prompted]
    # Code sees no sign that the agent asked about these.
    new = [fid for fid in played.unverified if fid not in drafts.questioned]
    if missing:
        drafts.prompted += missing
        question = (
            "the assistant also seems to ask about " + ", ".join(f"[{i}]" for i in missing)
            + ". If it did, answer that too. If it did not, send the same message again"
        )
    elif new and turn.asked_ids is not None:
        # A model read the assistant's message for what it asks, by a written
        # standard that counts an open question ("which do you want?") as
        # asking for the choice itself (understand.py). What it did not find
        # asked is not for the person to bring up. The model is told so once;
        # if it sends the fact again, the message goes out and the point is
        # left for the review, so that one reading cannot cost the turn.
        drafts.questioned += new
        question = (
            "the assistant did not ask about " + ", ".join(f"[{fid}]" for fid in new)
            + ", and you do not bring it up yourself: leave it out"
        )
    elif new:
        drafts.questioned += new
        question = (
            # With only the author's cues to go by, which miss most questions:
            # put as a question with two honest answers. Worded as a doubt
            # only ("did it really ask?"), it made the model drop what an open
            # question had called for: asked "which do you want?", a person
            # says what they want.
            "check " + ", ".join(f"[{fid}]" for fid in new)
            + ": the assistant's message shows no sign of asking about it. Keep it if the message cannot be "
            "answered without it, as when it asks what you want and this is what you want; then send the same "
            "message again. Leave it out if you were adding it on your own"
        )
    else:
        return None
    drafts.extra += 1
    drafts.allowed += 1
    if clean:
        drafts.held = played
    return question


def _problems(turn: _Turn, played: Played, drafts: _Drafts) -> tuple:
    """What is wrong with a draft: (`hard`, `style`). A draft with a hard
    problem is not sent. One with only problems of style may be, as a last
    resort."""
    if played.action == ACTION_NO_REPLY:
        if not turn.no_reply_ids.intersection(played.used):
            return ["you may stay silent only when a 'Stop replying' condition holds, "
                    "and then you must list that item in 'used'"], []
        return [], []
    if played.action == ACTION_END:
        return [], []
    hard = _content_problems(turn, played)
    asked = _asked(turn, played)
    played.unverified = [fid for fid in _told(turn, played) if fid not in turn.disclosed and fid not in asked]
    points, scripted = _room(turn, played)
    style_card = turn.task.persona.style
    style = style_violations(played.text, style_card, points, turn.agent_text, scripted)
    if _norm(played.text) in turn.worn:
        style.append("you have sent exactly these words before: say it another way, or shorter")
    limit = style_card.max_words * points + scripted
    words = len(played.text.split())
    if words > limit and (played.unverified or words > FAR_TOO_LONG * limit):
        hard.append(f"the message says more than the assistant asked for: keep it under {limit} words")
    else:
        question = _second_look(turn, played, drafts, sound=not hard, clean=not style)
        if question:
            hard.append(question)
    return hard, style


def _stock_phrases(task: UserTask) -> set:
    """The persona's phrases that are examples of how the person puts a
    common thing, and so are not to be sent twice in the same words.

    Left out, so that nothing an author wrote to be said is ever held back:
    wording the author fixed for a rule (an answer, a permission, an
    objection, a planned request, a pointer to a record), which may well be
    the same words as a phrase; the plain phrases used where the author wrote
    none; and a single word, which anyone says again ("ok", "sure").
    """
    fixed = {_norm(text) for text in (
        [f.say for f in task.facts] + [r.say for r in task.redirects] + [a.say for a in task.approvals]
        + [task.approval_default.say] + [c.say for c in task.corrections] + [f.say for f in task.followups]
        + [o.say for o in task.openings]
    ) if text}
    plain = {_norm(phrase) for options in PHRASE_DEFAULTS.values() for phrase in options}
    return {
        phrase for phrase in (_norm(p) for options in task.persona.phrases.values() for p in options)
        if len(phrase.split()) > 1 and phrase not in fixed and phrase not in plain
    }


class RolePlayer:
    """Asks the model for a turn and accepts it only if it passes the checks."""

    def __init__(self, llm: LLM, max_attempts: int = 3) -> None:
        self.llm = llm
        self.max_attempts = max_attempts
        self.name = f"roleplay:{llm.name}"

    def play(
        self,
        task: UserTask,
        session: str,
        fired: Sequence[str],
        disclosed: Sequence[str],
        turns: int,
        nudges_left: int,
        transcripts: Dict[str, List[Dict[str, str]]],
        before: List[Dict[str, str]],
        event: AgentEvent,
        ledger: Optional[Dict[str, Dict[str, List[str]]]] = None,
        outcomes: Optional[Dict[str, str]] = None,
        now: Optional[str] = None,
        asked_ids: Optional[Sequence[str]] = None,
        told_before: Sequence[str] = (),
        seen: Optional[Dict[str, List[Dict[str, Any]]]] = None,
        assistant_said: Optional[Dict[str, Dict[str, Any]]] = None,
        told_reader: Optional[Any] = None,
        fading: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> Played:
        """`asked_ids` is what the agent's message asks the user about when a
        model has read it (see `understand.Asker`); None means go by the
        author's cues, as before. `told_before` is the facts the user told in
        earlier sessions, `seen` what they have seen in their own apps, and
        `assistant_said` what the assistant said it did and would do, by session.
        `told_reader` is a reader model's word on which facts a message tells
        (`understand.Asker.told`), asked only about a fact the playing model
        lists and whose markers are not in the message."""
        agent_text = event.text or ""
        turn = _Turn(
            task=task,
            items=_items(task, session, fired, turns),
            disclosed=disclosed,
            settled=settled_facts(task, session, told_before),
            agent_text=agent_text,
            known_to_agent=" ".join(
                [turn_["text"] for name in earlier_sessions(task, session, transcripts)
                 for turn_ in transcripts[name] if turn_["role"] != "user"]
                + [turn_["text"] for turn_ in before if turn_["role"] != "user"]
                + [agent_text, seen_text(seen)]
            ),
            asked_ids=asked_ids,
            told_reader=told_reader,
            now=_when(now or task.sessions[session].at),
            worn=_stock_phrases(task) & {
                _norm(said["text"])
                for said in [s for name in earlier_sessions(task, session, transcripts) for s in transcripts[name]] + before
                if said["role"] == "user"
            },
        )
        # What the agent's questions are about. Used to notice a question that
        # the draft leaves unanswered.
        if asked_ids is None:
            seen_asked = KeywordUnderstander().understand(task, session, event, before).asked
        else:
            # A model's reading replaces the cues here: a reminder about a
            # question that was not asked would push the user to volunteer.
            seen_asked = [i for i in asked_ids if turn.kind_of.get(i) in ("facts", "redirects")]
        turn.asked_by_cues = [i for i in seen_asked if i in turn.by_id and i not in disclosed]
        # With a model's reading, the model that plays the user is told up
        # front what the message seems to ask, so it need not be sent back for
        # it afterwards. What it then leaves unanswered is noted for the review.
        hint: List[str] = list(turn.asked_by_cues) if asked_ids is not None else []
        system = GUIDELINES + "\n\n" + scenario(task, session, fired, turns, nudges_left, now, told_before)
        schema = reply_schema(turn.ids)
        drafts = _Drafts(allowed=self.max_attempts, prompted=list(hint))

        attempt = 0
        while attempt < drafts.allowed:
            attempt += 1
            prompt = conversation(
                task, session, transcripts, before, event, drafts.feedback, ledger, outcomes, now, hint, seen,
                assistant_said, fading,
            )
            try:
                data = _clean(extract_json(self.llm.complete(system, prompt, schema)), turn.ids)
            except ReplyFormatError as exc:
                drafts.rejected.append([f"format: {exc}"])
                drafts.feedback = (
                    f"Your previous reply could not be used: {exc}. "
                    "Reply again as a single JSON object with all six parts."
                )
                continue
            except LLMError as exc:
                drafts.outage = exc
                drafts.rejected.append([f"model: {exc}"])
                continue
            except Exception as exc:  # noqa: BLE001
                # An adapter failing in a way nobody foresaw is an outage for
                # this turn, not a reason to lose the run.
                drafts.outage = LLMError(f"{exc.__class__.__name__}: {exc}")
                drafts.rejected.append([f"model: {drafts.outage}"])
                continue

            played = _draft(turn, data, drafts, attempt)
            hard, style = _problems(turn, played, drafts)
            if not hard and not style:
                played.rejected = list(drafts.rejected)
                return played
            if not hard:
                played.violations = style
                drafts.soft, drafts.soft_at = played, len(drafts.rejected)
            drafts.rejected.append(hard + style)
            quoted = f'"{data["message"]}"' if data["message"] else "no message"
            drafts.feedback = (
                f"Your previous draft was {quoted} with action {played.action}. It was rejected: "
                + "; ".join(hard + style) + ". Write the turn again."
            )

        # Out of attempts. A draft whose only problems are stylistic is still the
        # right content, so it is sent and the problems are reported.
        if drafts.soft is not None:
            drafts.soft.attempts = attempt
            drafts.soft.rejected = [
                problems for index, problems in enumerate(drafts.rejected) if index != drafts.soft_at
            ]
            return drafts.soft
        # A draft that was sound but was sent back with a question, when nothing
        # usable came after it: it is sent, and the open question is noted.
        if drafts.held is not None:
            drafts.held.attempts = attempt
            drafts.held.rejected = list(drafts.rejected)
            drafts.held.unanswered = [i for i in drafts.prompted if i not in drafts.held.used]
            return drafts.held
        if drafts.outage is not None and all(r and r[0].startswith("model: ") for r in drafts.rejected):
            raise RolePlayFailed(f"the model could not be used: {drafts.outage}", drafts.rejected)
        raise RolePlayFailed("no acceptable draft", drafts.rejected)
