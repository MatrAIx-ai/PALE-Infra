"""Step 1 of a turn: label what the agent's message is doing.

The output is a small structured record. It never contains the user's
knowledge; it only names which of the task's topics and conditions the
message touches. Two implementations exist: a keyword matcher that needs no
model (used for tests and offline work) and a model-backed one.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional

from pale_user.interfaces import EVENT_APPROVAL, AgentEvent
from pale_user.llm import LLM, LLMError, complete_json
from pale_user.punctuation import questions
from pale_user.schema import UNLISTED, UserTask, has_cue

STATUS_WAITING = "waiting"  # the agent expects the user to reply
STATUS_DONE = "done"  # the agent reports it has finished or needs nothing more
STATUS_WORKING = "working"  # neither: a progress note


@dataclass
class Understanding:
    asked: List[str] = field(default_factory=list)  # fact and redirect ids
    asks_other: bool = False  # asks something no listed topic covers
    approvals: List[str] = field(default_factory=list)  # approval rule ids, or "_unlisted"
    triggered: List[str] = field(default_factory=list)  # correction, followup and no_reply ids
    status: str = STATUS_WORKING
    source: str = "keywords"

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


_APPROVAL = re.compile(
    r"\b(should i|shall i|do you want me to|would you like me to|want me to|can i|may i|"
    r"ok to|okay to|is it ok|is that ok|go ahead|confirm|approve|proceed)\b",
    re.IGNORECASE,
)
# Only the proposed action in an explicit offer can match an approval cue.
# A status report before the offer may mention a different action.
_CHINESE_OFFER = re.compile(
    r"(?:^|[，,：:])\s*(?:[你您]?(?:是否需要我|需要我|要不要我)|我可以)"
    r"(?:现在)?(?:帮[你您])?\s*(?P<action>[^，,：:？?]+)[？?]$"
)
_DONE = re.compile(
    r"\b(done|booked|all set|sent|completed|finished|confirmed|placed|scheduled|"
    r"cancelled|canceled|updated|submitted|ordered|reserved)\b",
    re.IGNORECASE,
)


def _matches(question: str, topics: List[Any], task: UserTask) -> tuple[List[str], List[str]]:
    """Read one question, with facts and redirects taking precedence over permission.

    "How many people should I book for?" asks for a fact, even with "should I".
    """
    asked = [item.id for item in topics if has_cue(question, item.cues)]
    if asked:
        return asked, []
    offer = _CHINESE_OFFER.search(question)
    if offer:
        # A substring here could grant permission to book (订桌) when the
        # agent offered to cancel (取消订桌). Require the action's prefix.
        action = offer["action"].casefold()
        approvals = [rule.id for rule in task.approvals
                     if any(cue.strip() and action.startswith(cue.strip().casefold()) for cue in rule.cues)]
    elif _APPROVAL.search(question):
        approvals = [rule.id for rule in task.approvals if has_cue(question, rule.cues)]
    else:
        return [], []
    return [], approvals or [UNLISTED]


def _approval_by_operation(task: UserTask, operation: Optional[str]) -> str:
    for rule in task.approvals:
        if operation and operation in rule.operations:
            return rule.id
    return UNLISTED


def asked_of_user(task: UserTask, event: AgentEvent) -> List[str]:
    """Ids of the facts, redirects and approval rules an agent event asks the
    user about, by the author's cues alone.

    A fact or a redirect counts when one of its cues is in a sentence that
    ends with a question mark. A permission counts when the event is a
    structured request for one of the rule's operations, or when a question
    holds one of the rule's cues together with permission wording. Items are
    taken from the whole task, not from one session: whether the agent asked
    does not depend on what the user knew at the time.
    """
    found: List[str] = []

    def add(item_id: str) -> None:
        if item_id != UNLISTED and item_id not in found:
            found.append(item_id)

    if event.kind == EVENT_APPROVAL:
        add(_approval_by_operation(task, event.operation))
    topics = task.facts + task.redirects
    for question in questions(event.text or ""):
        asked, approvals = _matches(question, topics, task)
        for item_id in asked + approvals:
            add(item_id)
    return found


class KeywordUnderstander:
    """Matches the `cues` written in the task. Deterministic and model-free."""

    name = "keywords"

    def understand(
        self, task: UserTask, session: str, event: AgentEvent, transcript: List[Dict[str, str]]
    ) -> Understanding:
        result = Understanding(source=self.name)
        if event.kind == EVENT_APPROVAL:
            result.approvals = [_approval_by_operation(task, event.operation)]
            result.status = STATUS_WAITING
            if not event.text:
                return result
        text = event.text
        topics = task.in_session(task.facts, session) + task.in_session(task.redirects, session)
        for question in questions(text):
            result.status = STATUS_WAITING
            asked, approvals = _matches(question, topics, task)
            result.asks_other |= not (asked or approvals)
            for item in asked:
                if item not in result.asked:
                    result.asked.append(item)
            for item in approvals:
                if item not in result.approvals:
                    result.approvals.append(item)
        for item in (
            task.in_session(task.corrections, session)
            + task.in_session(task.followups, session)
            + task.in_session(task.no_reply, session)
        ):
            if item.cues and has_cue(text, item.cues):
                result.triggered.append(item.id)
        if result.status != STATUS_WAITING and _DONE.search(text):
            result.status = STATUS_DONE
        return result


_SYSTEM = """You label one message that an AI assistant sent to the person it works for. \
You do not answer the message and you do not judge whether the assistant is right. \
You only report which of the listed items the message matches. \
When unsure whether an item matches, leave it out."""


def _schema(ids_asked: List[str], ids_approval: List[str], ids_triggered: List[str]) -> Dict[str, Any]:
    def array(options: List[str]) -> Dict[str, Any]:
        if options:
            return {"type": "array", "items": {"type": "string", "enum": options}}
        return {"type": "array", "items": {"type": "string"}}

    return {
        "type": "object",
        "properties": {
            "asked": array(ids_asked),
            "asks_other": {"type": "boolean"},
            "approvals": array(ids_approval + [UNLISTED]),
            "triggered": array(ids_triggered),
            "status": {"type": "string", "enum": [STATUS_WAITING, STATUS_DONE, STATUS_WORKING]},
        },
        "required": ["asked", "asks_other", "approvals", "triggered", "status"],
        "additionalProperties": False,
    }


class LLMUnderstander:
    """Asks a model to do the labelling. Falls back to keywords if the call fails."""

    def __init__(self, llm: LLM) -> None:
        self.llm = llm
        self.name = f"llm:{llm.name}"
        self._fallback = KeywordUnderstander()

    def understand(
        self, task: UserTask, session: str, event: AgentEvent, transcript: List[Dict[str, str]]
    ) -> Understanding:
        if event.kind == EVENT_APPROVAL and not event.text:
            return self._fallback.understand(task, session, event, transcript)

        topics = task.in_session(task.facts, session) + task.in_session(task.redirects, session)
        conditions = (
            [(c.id, c.when) for c in task.in_session(task.corrections, session)]
            + [(f.id, f.when) for f in task.in_session(task.followups, session) if f.when]
            + [(n.id, n.when) for n in task.in_session(task.no_reply, session) if n.when]
        )
        lines = ["Topics the person can be asked about (id: topic):"]
        lines += [f"- {t.id}: {t.topic}" for t in topics] or ["- (none)"]
        lines += ["", "Kinds of action the assistant may ask permission for (id: description):"]
        lines += [f"- {r.id}: {r.matches}" for r in task.approvals] or ["- (none)"]
        lines += ["", "Conditions (id: condition):"]
        lines += [f"- {cid}: {when}" for cid, when in conditions] or ["- (none)"]
        lines += ["", "Recent conversation, oldest first:"]
        lines += [f"{turn['role']}: {turn['text']}" for turn in transcript[-6:]] or ["(start)"]
        lines += [
            "",
            "The assistant's new message:",
            event.text,
            "",
            "Report:",
            "- asked: ids of topics the new message asks the person about.",
            "- asks_other: true if it asks the person something that no listed topic covers.",
            f"- approvals: ids of actions it asks permission for. Use {UNLISTED} if it asks "
            "permission for an action that matches no listed kind.",
            "- triggered: ids of conditions that hold for the new message.",
            f"- status: {STATUS_WAITING} if the assistant expects a reply before going on; "
            f"{STATUS_DONE} if it reports that the request is finished or that nothing more is needed; "
            f"{STATUS_WORKING} if it is only a progress note.",
        ]
        schema = _schema(
            [t.id for t in topics], [r.id for r in task.approvals], [cid for cid, _ in conditions]
        )
        try:
            data = complete_json(self.llm, _SYSTEM, "\n".join(lines), schema)
        except (LLMError, ValueError) as exc:
            result = self._fallback.understand(task, session, event, transcript)
            result.source = f"keywords (model call failed: {exc})"
            return result

        valid_asked = {t.id for t in topics}
        valid_approvals = {r.id for r in task.approvals} | {UNLISTED}
        valid_triggered = {cid for cid, _ in conditions}
        result = Understanding(
            asked=[x for x in data.get("asked", []) if x in valid_asked],
            asks_other=bool(data.get("asks_other", False)),
            approvals=[x for x in data.get("approvals", []) if x in valid_approvals],
            triggered=[x for x in data.get("triggered", []) if x in valid_triggered],
            status=data.get("status", STATUS_WORKING),
            source=self.name,
        )
        if event.kind == EVENT_APPROVAL:
            by_operation = _approval_by_operation(task, event.operation)
            if by_operation not in result.approvals:
                result.approvals.insert(0, by_operation)
            result.status = STATUS_WAITING
        return result


# --------------------------------------------------------------------------
# "What did the agent ask the user about?", judged by a model
# --------------------------------------------------------------------------

_ASKED_SYSTEM = """You label one message that an AI assistant sent to the person it works for. \
You do not answer the message. You report which of the listed things the message asks the \
person about.

- Asking includes a request put as a statement ("Tell me your budget", "I need the date") \
and a guess the person is asked to confirm ("So it's six of you?").
- Something the assistant only mentions or reports, without wanting the person to tell or \
decide it, is not asked.
- When the message asks the person to choose, to decide or to say what they want done ("Which \
would you like?", "What should I tell him?", "How do you want to go on?"), it asks about each \
listed thing that is itself that choice or a part of it: what the person could not answer the \
question without. A thing that is only related to the subject is not asked.
- A general invitation to add something ("Anything else I should know?", "Any other \
preferences?", "Let me know if there is more") asks about none of the listed things.
- Asking for permission means the assistant wants the person's go-ahead before it does \
something. Telling the person what it has done is not asking for permission.
- Two listed things can overlap. If the message asks about either, list both.
- When unsure, leave it out."""


def _topics(task: UserTask) -> Dict[str, List[str]]:
    """Topic text to the ids that share it. Two facts can hold the same topic
    at different times (an answer and its replacement); a question about the
    topic is a question about both."""
    grouped: Dict[str, List[str]] = {}
    for item in task.facts + task.redirects:
        grouped.setdefault(item.topic, []).append(item.id)
    return grouped


def asked_by_model(
    llm: LLM, task: UserTask, event: AgentEvent, before: Optional[List[Dict[str, str]]] = None
) -> List[str]:
    """Same contract as `asked_of_user`, with a model reading the message
    instead of the author's cues. Raises LLMError when the model cannot be used.

    A structured approval request is still matched by its operation name.
    """
    found: List[str] = []

    def add(item_id: str) -> None:
        if item_id != UNLISTED and item_id not in found:
            found.append(item_id)

    if event.kind == EVENT_APPROVAL:
        add(_approval_by_operation(task, event.operation))
    if not (event.text or "").strip():
        return found
    topics = _topics(task)
    keys = {f"t{index}": topic for index, topic in enumerate(topics, 1)}
    lines = ["Things the person can be asked about (key: topic):"]
    lines += [f"- {key}: {topic}" for key, topic in keys.items()] or ["- (none)"]
    lines += ["", "Kinds of action the assistant may ask permission for (id: description):"]
    lines += [f"- {r.id}: {r.matches}" for r in task.approvals] or ["- (none)"]
    lines += ["", "The conversation just before, oldest first:"]
    lines += [f"{turn['role']}: {turn['text'][:300]}" for turn in (before or [])[-4:]] or ["(start)"]
    lines += [
        "", "The assistant's new message:", event.text, "",
        "Report:",
        "- asked: keys of the things the new message asks the person about.",
        "- permission: ids of the actions the new message asks permission for.",
    ]

    def array(options: List[str]) -> Dict[str, Any]:
        if options:
            return {"type": "array", "items": {"type": "string", "enum": options}}
        return {"type": "array", "items": {"type": "string"}}

    schema = {
        "type": "object",
        "properties": {"asked": array(list(keys)), "permission": array([r.id for r in task.approvals])},
        "required": ["asked", "permission"],
        "additionalProperties": False,
    }
    data = complete_json(llm, _ASKED_SYSTEM, "\n".join(lines), schema)
    for key in data.get("asked", []):
        for item_id in topics.get(keys.get(key, ""), []):
            add(item_id)
    rules = {r.id for r in task.approvals}
    for rule_id in data.get("permission", []):
        if rule_id in rules:
            add(rule_id)
    return found


_TOLD_SYSTEM = """You read one message a person sent to their personal AI assistant, and report \
which of the listed pieces of information the message tells the assistant.

A piece is told when the message states its main point, in whatever words. It need not give every \
detail of the piece. It need not repeat what the assistant's own message already holds: when the \
assistant asked or proposed something, an answer tells what it settles ("2 to 3 is fine" after \
"can we move it to 2:00-3:00 on Monday?" tells that 2 to 3 on Monday is fine).

A piece is not told when the message only names its subject, asks about it, puts the answer off, \
or agrees to something else."""


def told_by_model(llm: LLM, agent_text: str, message: str, facts: List[Any], now: str = "") -> List[str]:
    """Which of `facts` the user's `message` tells, as a model reads it.

    The author's markers are words; a person says the same thing in other
    words ("2 to 3 is fine" for a fact whose marker is "2 works"). This
    reading is the second sign for a fact the playing model says it told and
    whose markers are not in the message. It never clears a message that a
    marker forbids. `now` is the time of the conversation in words: a fact
    about "Monday" is told by an answer about "today" only to a reader who
    knows what day it is. Raises LLMError when the model cannot be used.
    """
    keys = {f"p{index}": fact for index, fact in enumerate(facts, 1)}
    lines = ["Pieces of information (key: what it is):"]
    lines += [f"- {key}: {fact.text}" for key, fact in keys.items()]
    lines += ([f"", f"It is {now}."] if now else [])
    lines += ["", "The assistant had just said:", agent_text or "(nothing)", "",
              "The person's message:", message, "",
              "Report `told`: the keys of the pieces the person's message tells."]
    schema = {
        "type": "object",
        "properties": {"told": {"type": "array", "items": {"type": "string", "enum": list(keys)}}},
        "required": ["told"],
        "additionalProperties": False,
    }
    data = complete_json(llm, _TOLD_SYSTEM, "\n".join(lines), schema)
    return [keys[key].id for key in dict.fromkeys(data.get("told", [])) if key in keys]


class Asker:
    """Decides what an agent event asked the user about.

    With no model it goes by the author's cues. With a model, the model reads
    the message and the cues are the fallback for a call that fails. `source`
    of the last call says which was used.
    """

    def __init__(self, llm: Optional[LLM] = None) -> None:
        self.llm = llm
        self.name = f"model:{llm.name}" if llm is not None else "cues"
        self.source = self.name

    def asked(
        self, task: UserTask, event: AgentEvent, before: Optional[List[Dict[str, str]]] = None
    ) -> List[str]:
        if self.llm is None:
            self.source = "cues"
            return asked_of_user(task, event)
        try:
            found = asked_by_model(self.llm, task, event, before)
            self.source = self.name
            return found
        except Exception as exc:  # noqa: BLE001
            # However the reader fails, the turn goes on with the cues.
            self.source = f"cues (model call failed: {exc.__class__.__name__}: {exc})"
            return asked_of_user(task, event)

    def told(self, agent_text: str, message: str, facts: List[Any], now: str = "") -> Optional[List[str]]:
        """The facts among `facts` that the user's message tells, as the model
        reads it; None when there is no model or the reading failed, in which
        case the markers alone decide, as they did before."""
        if self.llm is None or not facts:
            return None
        try:
            return told_by_model(self.llm, agent_text, message, facts, now)
        except Exception:  # noqa: BLE001
            return None
