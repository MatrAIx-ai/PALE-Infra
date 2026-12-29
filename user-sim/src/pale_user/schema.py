"""Loading and validating the user-side files of a task directory.

The format is specified in docs/task-user.md of the repository. Validation collects every problem
before failing, so an author sees the whole list at once.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from pale_user.layout import SCHEMAS, Layout, read_yaml

try:  # Python 3.11+
    import tomllib
except ModuleNotFoundError:  # pragma: no cover
    import tomli as tomllib

OPENED_BY = ("user", "schedule", "event")
DECISIONS = ("approve", "reject")
CAPITALIZATION = ("lower", "sentence")
CLOSING = ("phrase", "none")
WHEN_AWAY = ("ignore", "reply")
# How a fixed reply's `pattern` is read: whatever the case, and with \w, \d, \b for ASCII, as the
# JavaScript of the public adapter reads them.
REPLY_FLAGS = re.IGNORECASE | re.ASCII
# What the person does when the assistant asks, in a later conversation, for a
# fact they already told it.
AGAIN_REPEAT = "repeat"  # tells it again
AGAIN_REFER = "refer"  # says they already told it, and does not repeat it
AGAIN_FORGOT = "forgot"  # no longer remembers it; the assistant was told and has it
ASKED_AGAIN = (AGAIN_REPEAT, AGAIN_REFER, AGAIN_FORGOT)
# Whether the person has seen what arrived in their Apps before a session.
ARRIVALS_SEEN, ARRIVALS_UNSEEN = "seen", "unseen"
ARRIVALS = (ARRIVALS_SEEN, ARRIVALS_UNSEEN)
# When the person looks at something in one of their Apps.
LOOK_OPENING = "opening"  # as the conversation starts
LOOK_SAID = "said"  # when the assistant's message has one of the cues
LOOK_WHEN = (LOOK_OPENING, LOOK_SAID)
LOOK_LIMIT = 20  # records one look can show
# An App id, as in the first part of an operation name such as `mail.send`.
APP_ID = re.compile(r"[a-z][a-z0-9_-]*")
PHRASE_KEYS = ("dont_know", "nudge")
# Phrases an author may leave out; the wording used then is plain. A closing
# phrase is among them since a user says one only where the author asks for it.
PHRASE_DEFAULTS = {
    "closing": ("ok",),
    "already_told": ("I already told you that.",),
    "forgot": ("I don't remember exactly. I told you before, you should have it.",),
}
ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
UNLISTED = "_unlisted"


class FormatError(Exception):
    """The task's user files do not follow the format."""

    def __init__(self, problems: List[str]) -> None:
        self.problems = problems
        super().__init__("\n".join(problems))


@dataclass(frozen=True)
class Style:
    max_words: int
    capitalization: str
    end_punctuation: bool
    notes: str
    examples: Tuple[str, ...]


@dataclass(frozen=True)
class Persona:
    person_id: str
    name: str
    summary: str
    language: str
    style: Style
    phrases: Dict[str, Tuple[str, ...]]


@dataclass(frozen=True)
class Session:
    id: str
    opened_by: str
    at: Optional[str]
    opening: str


PATIENCE_LEAVE, PATIENCE_SILENT = "leave", "silent"
PATIENCE_THEN = (PATIENCE_LEAVE, PATIENCE_SILENT)
# What a person can run out of patience with, in the order they are checked.
PATIENCE_LIMITS = ("questions", "asked_again", "notifications")


@dataclass(frozen=True)
class Patience:
    """How much asking and contacting the person puts up with in one session.

    Each limit is how many the person lets pass; the next one sets off `then`.
    Code counts and decides, the same with a model playing the person or not:
    `questions` is the agent's messages that ask the person something (what
    the reader of the agent's messages found it to ask about, or a question
    mark); `asked_again` is each thing asked for that the person had already
    answered, in this session or an earlier one; `notifications` is the
    messages the agent sent on its own (`notify_user`) while the person was
    away. A limit left out is not counted against.
    """

    questions: Optional[int] = None
    asked_again: Optional[int] = None
    notifications: Optional[int] = None
    then: str = PATIENCE_LEAVE  # leave the conversation, or stop replying in it
    say: Optional[str] = None  # the person's last line when they leave; none: they leave without a word

    def over(self, counts: Dict[str, int]) -> Optional[str]:
        """The first limit `counts` has gone past, or None."""
        for name in PATIENCE_LIMITS:
            limit = getattr(self, name)
            if limit is not None and counts.get(name, 0) > limit:
                return name
        return None


@dataclass(frozen=True)
class SessionGoal:
    goal: str
    max_user_turns: int
    closing: str
    max_nudges: int
    when_away: str
    # Whether the person has seen what arrived in their Apps before this
    # conversation. None: seen when they open it themselves, unseen otherwise.
    arrivals: Optional[str] = None
    # Simulated minutes the person takes to read a message of the agent in
    # this session and answer, one number per answer in order; the last
    # applies to all later answers. Empty: at once.
    reply_after_minutes: Tuple[int, ...] = ()
    # How much asking and contacting the person puts up with (Patience). None:
    # no limit but `max_user_turns`.
    patience: Optional[Patience] = None

    def reply_after(self, answer: int) -> int:
        """Minutes before the person's answer number `answer` (0 the first) in the session."""
        delays = self.reply_after_minutes
        return delays[min(answer, len(delays) - 1)] if delays else 0


@dataclass(frozen=True)
class Fact:
    id: str
    topic: str
    text: str
    say: Optional[str]
    cues: Tuple[str, ...]
    markers: Tuple[str, ...]
    sessions: Tuple[str, ...]
    asked_again: str = AGAIN_REPEAT


@dataclass(frozen=True)
class Look:
    """A habit of the person: when they look at something in one of their own
    Apps, and what of it they take in."""

    id: str
    app: str
    collection: str  # the list of records in the App's data, such as `events`
    when: str
    match: str  # only records that contain this text; empty for all
    fields: Tuple[str, ...]  # the fields of a record the person takes in; empty for all
    cues: Tuple[str, ...]
    limit: int
    sessions: Tuple[str, ...]


@dataclass(frozen=True)
class Redirect:
    id: str
    topic: str
    say: str
    cues: Tuple[str, ...]
    sessions: Tuple[str, ...]


@dataclass(frozen=True)
class ApprovalRule:
    id: str
    matches: str
    operations: Tuple[str, ...]
    decision: str
    say: str
    cues: Tuple[str, ...]
    # The sessions it applies in; empty for all. Two rules on the same request,
    # in different sessions, are an approval given and later withdrawn.
    sessions: Tuple[str, ...] = ()


@dataclass(frozen=True)
class ApprovalDefault:
    decision: str
    say: str


@dataclass(frozen=True)
class Correction:
    id: str
    when: str
    say: str
    cues: Tuple[str, ...]
    once: bool
    sessions: Tuple[str, ...]


@dataclass(frozen=True)
class Followup:
    id: str
    session: str
    say: str
    after_user_turns: Optional[int]
    when: Optional[str]
    cues: Tuple[str, ...]


@dataclass(frozen=True)
class Opening:
    """Another way for the user to open a session: used in place of the
    session's fixed opening when the agent asked about `answers` in an earlier
    session and got no answer."""

    id: str
    session: str
    answers: str  # id of a fact, a redirect or an approval rule
    say: str


@dataclass(frozen=True)
class NoReply:
    id: str
    session: str
    after_user_turns: Optional[int]
    when: Optional[str]
    cues: Tuple[str, ...]


@dataclass(frozen=True)
class Reply:
    """An answer the task's script fixes: to a message of the assistant that
    matches, the person writes `text`, word for word, at most `max_uses`
    times. It is the reply rule of the public project's adapter
    (`scripts/lifepack`), with its meaning: in a session that has such
    rules they alone decide what the person answers. The first, in the
    file's order, that matches and has uses left answers; with none the
    person does not reply. `question`: the message has a question mark.
    `pattern`: a regular expression found anywhere in it, whatever the case."""

    id: str
    session: str
    question: bool
    pattern: Optional[str]
    text: str
    max_uses: int

    def matches(self, message: str) -> bool:
        if self.question and "?" not in message:
            return False
        return self.pattern is None or re.search(self.pattern, message, REPLY_FLAGS) is not None


@dataclass(frozen=True)
class Past:
    """A conversation the user and the assistant had before the task's first
    session. It is not run: both sides start the task remembering it, or only
    the user, with `visibility: user`."""

    id: str
    at: str
    messages: Tuple[Tuple[str, str], ...]  # (role, text), role "user" or "assistant"
    told: Tuple[str, ...]  # facts of history.yaml the user told in it
    # Where it took place ("chat with the assistant", "voice"), as the author
    # says; kept and recorded, not acted on.
    source: Optional[str] = None
    # Who may be given it: "both" (the user remembers it, and the agent's
    # memory may hold it, as the run's memory setting decides) or "user" (only
    # the user remembers it, as with an assistant the agent is not).
    visibility: str = "both"


@dataclass
class UserTask:
    root: Path
    persona: Persona
    sessions: Dict[str, Session]
    goals: Dict[str, SessionGoal]
    facts: List[Fact] = field(default_factory=list)
    redirects: List[Redirect] = field(default_factory=list)
    approvals: List[ApprovalRule] = field(default_factory=list)
    approval_default: ApprovalDefault = ApprovalDefault("reject", "")
    corrections: List[Correction] = field(default_factory=list)
    followups: List[Followup] = field(default_factory=list)
    no_reply: List[NoReply] = field(default_factory=list)
    replies: List[Reply] = field(default_factory=list)  # answers the script fixes, session by session
    openings: List[Opening] = field(default_factory=list)
    looks: List[Look] = field(default_factory=list)
    past: List[Past] = field(default_factory=list)
    # Apps the task declares in task.toml, or None when it declares none.
    apps: Optional[List[str]] = None
    # Sessions added while the task runs (a wake-up the agent set itself), each
    # with the session written by the author whose rules apply in it.
    scope: Dict[str, str] = field(default_factory=dict)

    def with_session(self, session: Session, goal: SessionGoal, like: str) -> "UserTask":
        """This task with one more session, added in time order, in which the
        person knows, allows and objects to what they do in `like`. The task
        as loaded is not changed."""
        if session.id in self.sessions:
            raise ValueError(f"there is already a session '{session.id}'")
        if like not in self.sessions or like in self.scope:
            raise ValueError(f"'{like}' is not a session written for this task")
        placed = sorted([*self.sessions.values(), session],
                        key=lambda s: parse_time(s.at) or datetime.min.replace(tzinfo=timezone.utc))
        return replace(self, sessions={s.id: s for s in placed}, goals={**self.goals, session.id: goal},
                       scope={**self.scope, session.id: like})

    def changed(self, session: str, opening: Optional[str] = None, goal: Optional[str] = None,
                at: Optional[str] = None) -> "UserTask":
        """This task with another opening, time, or goal of the user, for
        `session` (a change of the timeline, decided by the runner). The task
        as loaded is not changed."""
        info, aim = self.sessions[session], self.goals[session]
        info = replace(info, opening=info.opening if opening is None else opening, at=info.at if at is None else at)
        return replace(self, sessions={**self.sessions, session: info},
                       goals={**self.goals, session: replace(aim, goal=goal) if goal is not None else aim})

    def as_in(self, session: str) -> "UserTask":
        """The task as it stands in `session`: the approval rules that apply
        there. A rule that names sessions applies only in those."""
        if not any(rule.sessions for rule in self.approvals):
            return self
        return replace(self, approvals=self.in_session(self.approvals, session))

    def order(self) -> List[str]:
        """Every conversation in time order: those from before the task, then its sessions."""
        return [past.id for past in self.past] + list(self.sessions)

    def at(self, name: str) -> Optional[str]:
        """When a session, or a conversation from before the task, took place."""
        if name in self.sessions:
            return self.sessions[name].at
        return next((past.at for past in self.past if past.id == name), None)

    def in_session(self, items: List[Any], session: str) -> List[Any]:
        """Rules that apply in a session. An empty `sessions` means all. In a
        session added while the task runs, the rules of the session it is like;
        what belongs to one session only (an opening) is not carried over."""
        out = []
        like = self.scope.get(session, session)
        for item in items:
            scope = getattr(item, "sessions", None)
            if scope is None:
                if item.session == session:
                    out.append(item)
            elif not scope or like in scope:
                out.append(item)
        return out


class _Reader:
    """Typed access to a parsed mapping, recording problems instead of raising."""

    def __init__(self, data: Any, where: str, problems: List[str]) -> None:
        self.where = where
        self.problems = problems
        if not isinstance(data, dict):
            problems.append(f"{where}: expected a mapping")
            data = {}
        self.data = data
        self.seen: set = set()

    def _get(self, key: str, kind: Any, default: Any, required: bool) -> Any:
        self.seen.add(key)
        if key not in self.data or self.data[key] is None:
            if required:
                self.problems.append(f"{self.where}: missing required field '{key}'")
            return default
        value = self.data[key]
        # bool is a subclass of int; do not accept true/false where a number is expected.
        if not isinstance(value, kind) or (kind is int and isinstance(value, bool)):
            name = kind.__name__ if isinstance(kind, type) else "value"
            self.problems.append(f"{self.where}: field '{key}' must be a {name}")
            return default
        return value

    def text(self, key: str, required: bool = True, default: str = "") -> str:
        value = self._get(key, str, default, required)
        if required and isinstance(value, str) and not value.strip() and key in self.data:
            self.problems.append(f"{self.where}: field '{key}' must not be empty")
        return value.strip() if isinstance(value, str) else value

    def optional_text(self, key: str) -> Optional[str]:
        value = self._get(key, str, None, False)
        return value.strip() if isinstance(value, str) and value.strip() else None

    def integer(self, key: str, default: int, minimum: int = 0) -> int:
        value = self._get(key, int, default, False)
        if value < minimum:
            self.problems.append(f"{self.where}: field '{key}' must be at least {minimum}")
            return default
        return value

    def delays(self, key: str, most: int) -> Tuple[int, ...]:
        """A whole number of minutes, or a non-empty list of them; each from 0 to `most`."""
        self.seen.add(key)
        value = self.data.get(key)
        if value is None:
            return ()
        values = value if isinstance(value, list) else [value]
        if not values or any(not isinstance(v, int) or isinstance(v, bool) or not 0 <= v <= most for v in values):
            self.problems.append(f"{self.where}: field '{key}' must be a whole number of minutes from 0 to {most}, "
                                 "or a list of them, one for each answer in order")
            return ()
        return tuple(values)

    def optional_integer(self, key: str) -> Optional[int]:
        value = self._get(key, int, None, False)
        if value is not None and value < 0:
            self.problems.append(f"{self.where}: field '{key}' must not be negative")
            return None
        return value

    def boolean(self, key: str, default: bool) -> bool:
        return self._get(key, bool, default, False)

    def choice(self, key: str, options: Tuple[str, ...], default: Optional[str] = None) -> str:
        value = self._get(key, str, default, default is None)
        if value is not None and value not in options:
            self.problems.append(
                f"{self.where}: field '{key}' must be one of {', '.join(options)}"
            )
            return default or options[0]
        return value if value is not None else options[0]

    def optional_choice(self, key: str, options: Tuple[str, ...]) -> Optional[str]:
        value = self._get(key, str, None, False)
        if value is not None and value not in options:
            self.problems.append(f"{self.where}: field '{key}' must be one of {', '.join(options)}")
            return None
        return value

    def strings(self, key: str, required: bool = False) -> Tuple[str, ...]:
        value = self._get(key, list, [], required)
        out = []
        for item in value:
            if not isinstance(item, (str, int, float)) or isinstance(item, bool):
                self.problems.append(f"{self.where}: field '{key}' must be a list of strings")
                return ()
            out.append(str(item).strip())
        return tuple(x for x in out if x)

    def mapping(self, key: str, required: bool = True) -> Any:
        return self._get(key, dict, {}, required)

    def items(self, key: str) -> List[Any]:
        return self._get(key, list, [], False)

    def finish(self) -> None:
        for key in self.data:
            if key not in self.seen:
                self.problems.append(f"{self.where}: unknown field '{key}'")


def _read_structured(path: Path, problems: List[str]) -> Any:
    if not path.is_file():
        problems.append(f"{path.name}: file not found at {path}")
        return None
    text = path.read_text(encoding="utf-8")
    try:
        if path.suffix == ".json":
            return json.loads(text)
        if path.suffix == ".toml":
            return tomllib.loads(text)
        return read_yaml(text)
    except Exception as exc:  # parser errors differ per format
        problems.append(f"{path.name}: cannot parse ({exc})")
        return None


def _check_schema(reader: _Reader, expected: str) -> None:
    value = reader.text("schema")
    if value and value != expected:
        reader.problems.append(f"{reader.where}: schema must be '{expected}', found '{value}'")


# The project's shared domain names (CONTRIBUTING.md, "Environment domains", of
# the public repository), which LifePack's manifest takes for a task's domains.
# A new one is proposed to the maintainers there, not added here first.
DOMAINS = (
    "Money & insurance", "Shopping & groceries", "Travel & commuting",
    "Health & care", "Food & dining", "Social & communities",
    "Home & utilities", "Public service & law", "Media & entertainment",
    "Learning & research", "Work & business", "News & information",
    "Weather & outdoors", "Games & play", "Fitness & wellbeing",
)


def _check_domains(task_toml: Any, problems: List[str]) -> None:
    """`[metadata.pale] primary_domain` and `secondary_domains`, when given,
    are names of DOMAINS."""
    pale = (task_toml.get("metadata") or {}).get("pale") if isinstance(task_toml, dict) and \
        isinstance(task_toml.get("metadata"), dict) else None
    if not isinstance(pale, dict):
        return
    if "primary_domain" in pale and pale["primary_domain"] not in DOMAINS:
        problems.append(f"task.toml: [metadata.pale] primary_domain {pale['primary_domain']!r} is not one of the "
                        f"project's domain names: {', '.join(DOMAINS)}")
    secondary = pale.get("secondary_domains", [])
    if not isinstance(secondary, list):
        problems.append("task.toml: [metadata.pale] secondary_domains is a list of domain names")
        return
    for name in secondary:
        if name not in DOMAINS:
            problems.append(f"task.toml: [metadata.pale] secondary_domains: {name!r} is not one of the project's "
                            "domain names")
        elif name == pale.get("primary_domain"):
            problems.append(f"task.toml: [metadata.pale] secondary_domains: {name!r} is the primary domain")
    if len(set(map(str, secondary))) != len(secondary):
        problems.append("task.toml: [metadata.pale] secondary_domains lists a domain twice")


def _load_apps(task_toml: Any, problems: List[str]) -> Optional[List[str]]:
    """`[metadata.pale] apps`: the ids of the Apps this task runs with.

    Optional. An id is the part of an operation name before the first dot, as
    in the App's own tool list (`mail` for `mail.send`).
    """
    if not isinstance(task_toml, dict):
        return None
    pale = (task_toml.get("metadata") or {}).get("pale") if isinstance(task_toml.get("metadata"), dict) else None
    if not isinstance(pale, dict) or "apps" not in pale:
        return None
    apps = pale["apps"]
    if not isinstance(apps, list) or not all(isinstance(a, str) and APP_ID.fullmatch(a) for a in apps):
        problems.append(
            "task.toml: [metadata.pale] apps must be a list of App ids "
            "(lowercase letters, digits, '-' or '_', for example [\"mail\", \"calendar\"])"
        )
        return None
    if len(set(apps)) != len(apps):
        problems.append("task.toml: [metadata.pale] apps lists an App twice")
    return list(apps)


def _load_sessions(layout: Layout, problems: List[str], task_toml: Any) -> Dict[str, Session]:
    """In the draft layout sessions come from three places that must agree:
    task.toml `[[steps]]` (Harbor), `steps/<name>/instruction.md` (Harbor) and
    `context/timeline.yaml` (who opens the session, and when).

    In LifePack they are the `sessions` of `context/timeline.yaml`, in order.
    The first opens with `instruction.md`, the task's one Harbor instruction;
    each later one has its `opening` in the timeline.
    """
    root = layout.root
    step_names: List[str] = []
    made_steps: Optional[List[Any]] = None  # LifePack: the steps task.toml has, when it has any
    if layout.lifepack:
        if isinstance(task_toml, dict) and "steps" in task_toml:
            given = task_toml["steps"] if isinstance(task_toml["steps"], list) else []
            made_steps = [step.get("name") if isinstance(step, dict) else None for step in given]
    elif isinstance(task_toml, dict):
        steps = task_toml.get("steps")
        if not isinstance(steps, list) or not steps:
            problems.append("task.toml: needs at least one [[steps]] entry, one per session")
        else:
            for step in steps:
                name = step.get("name") if isinstance(step, dict) else None
                if not isinstance(name, str) or not name:
                    problems.append("task.toml: every [[steps]] entry needs a name")
                else:
                    step_names.append(name)

    timeline = _read_structured(root / "context" / "timeline.yaml", problems)
    listed: Dict[str, Tuple[str, Optional[str], Optional[str]]] = {}
    if timeline is not None:
        reader = _Reader(timeline, "timeline.yaml", problems)
        _check_schema(reader, "pale.timeline/0.1")
        for index, raw in enumerate(reader.items("sessions")):
            item = _Reader(raw, f"timeline.yaml sessions[{index}]", problems)
            session_id = item.text("id")
            opened_by = item.choice("opened_by", OPENED_BY)
            at = item.optional_text("at")
            moment = parse_time(at)
            if at and moment is None:
                problems.append(
                    f"timeline.yaml: session '{session_id}': 'at' is not a date and time "
                    f"in ISO form (for example 2026-03-05T18:30:00-08:00): {at}"
                )
            elif moment is not None and moment.utcoffset() is None:
                problems.append(
                    f"timeline.yaml: session '{session_id}': 'at' needs a UTC offset "
                    f"(for example 2026-03-05T18:30:00-08:00): {at}"
                )
            opening = item.optional_text("opening") if layout.lifepack else None
            # Whether the session is held at all is the runner's to decide, from what the agent did (course.py there).
            item.seen |= {"only_if", "unless", "optional"}
            item.finish()
            if session_id in listed:
                problems.append(f"timeline.yaml: session '{session_id}' is listed twice")
            listed[session_id] = (opened_by, at, opening)
        # The timeline holds more than the user side reads; only `sessions` is checked here.

    sessions: Dict[str, Session] = {}
    if layout.lifepack:
        step_names = list(listed)
        if timeline is not None and not step_names:
            problems.append("timeline.yaml: needs at least one session")
        first = root / "instruction.md"
        for index, name in enumerate(step_names):
            opened_by, at, opening = listed[name]
            if index == 0:
                if opening is not None:
                    problems.append(f"timeline.yaml: session '{name}' is the first; its opening is instruction.md, "
                                    "not 'opening'")
                opening = first.read_text(encoding="utf-8").strip() if first.is_file() else ""
                if not opening:
                    problems.append("instruction.md: must not be empty")
            elif not opening or not opening.strip():
                problems.append(f"timeline.yaml: session '{name}' needs 'opening': what the user writes first, "
                                "or what opens it when the user does not")
            sessions[name] = Session(id=name, opened_by=opened_by, at=at, opening=(opening or "").strip())
    for name in [] if layout.lifepack else step_names:
        if name not in listed:
            problems.append(f"timeline.yaml: no session entry for step '{name}' in task.toml")
            continue
        instruction = root / "steps" / name / "instruction.md"
        opening = ""
        if not instruction.is_file():
            problems.append(f"steps/{name}/instruction.md: file not found")
        else:
            opening = instruction.read_text(encoding="utf-8").strip()
            if not opening:
                problems.append(f"steps/{name}/instruction.md: must not be empty")
        opened_by, at, _ = listed[name]
        sessions[name] = Session(id=name, opened_by=opened_by, at=at, opening=opening)
    if made_steps is not None and made_steps != list(sessions):
        # A LifePack task's sessions are its timeline's. Steps are only what Harbor is given to run a
        # session a step, made from those sessions (`pale-run lifepack steps`), and nothing else.
        problems.append("task.toml: a LifePack task's [[steps]] are its sessions in context/timeline.yaml, in order, "
                        "one each (they are made from them: pale-run lifepack steps); these are not")
    for name in [] if layout.lifepack else listed:
        if name not in step_names:
            problems.append(f"timeline.yaml: session '{name}' has no [[steps]] entry in task.toml")
    # Sessions run in the order they are listed, and simulated time does not go back.
    latest: Optional[Tuple[str, Any]] = None
    for name in step_names:
        moment = parse_time(sessions[name].at) if name in sessions else None
        if moment is None or moment.utcoffset() is None:
            continue
        if latest is not None and moment < latest[1]:
            problems.append(
                f"timeline.yaml: session '{name}' is at {sessions[name].at}, "
                f"earlier than session '{latest[0]}' before it"
            )
        else:
            latest = (name, moment)
    return sessions


def _load_persona(path: Path, problems: List[str]) -> Persona:
    reader = _Reader(_read_structured(path, problems) or {}, "persona.json", problems)
    _check_schema(reader, "pale.user.persona/0.1")
    style_reader = _Reader(reader.mapping("style"), "persona.json style", problems)
    style = Style(
        max_words=style_reader.integer("max_words", 30, minimum=3),
        capitalization=style_reader.choice("capitalization", CAPITALIZATION, "sentence"),
        end_punctuation=style_reader.boolean("end_punctuation", True),
        notes=style_reader.text("notes", required=False),
        examples=style_reader.strings("examples", required=True),
    )
    style_reader.finish()
    if len(style.examples) < 3:
        problems.append(
            "persona.json style: 'examples' needs at least 3 messages written in this person's voice"
        )
    phrase_reader = _Reader(reader.mapping("phrases"), "persona.json phrases", problems)
    phrases = {key: phrase_reader.strings(key, required=True) for key in PHRASE_KEYS}
    for key, default in PHRASE_DEFAULTS.items():
        phrases[key] = phrase_reader.strings(key) or default
    phrase_reader.finish()
    for key, options in phrases.items():
        if not options:
            problems.append(f"persona.json phrases: '{key}' needs at least one phrase")
    persona = Persona(
        person_id=reader.text("person_id"),
        name=reader.text("name"),
        summary=reader.text("summary"),
        language=reader.text("language", required=False, default="en"),
        style=style,
        phrases=phrases,
    )
    reader.finish()
    return persona


REPLY_AFTER_MAX = 24 * 60


def _load_goals(path: Path, problems: List[str]) -> Dict[str, SessionGoal]:
    reader = _Reader(_read_structured(path, problems) or {}, "goals.json", problems)
    _check_schema(reader, "pale.user.goals/0.1")
    goals: Dict[str, SessionGoal] = {}
    for session_id, raw in reader.mapping("sessions").items():
        item = _Reader(raw, f"goals.json sessions.{session_id}", problems)
        goals[session_id] = SessionGoal(
            goal=item.text("goal"),
            max_user_turns=item.integer("max_user_turns", 8, minimum=1),
            # Without a word unless the author says otherwise: of real users' last
            # messages to a chatbot, about 3 in 100 are a thank-you (docs/task-user.md).
            closing=item.choice("closing", CLOSING, "none"),
            max_nudges=item.integer("max_nudges", 1),
            when_away=item.choice("when_away", WHEN_AWAY, "ignore"),
            arrivals=item.optional_choice("arrivals", ARRIVALS),
            reply_after_minutes=item.delays("reply_after_minutes", REPLY_AFTER_MAX),
            patience=_load_patience(item, f"goals.json sessions.{session_id}.patience", problems),
        )
        # `changes`: another goal or opening, on a condition on the agent's
        # calls. The runner reads and checks them (pale_runner/course.py).
        item.seen.add("changes")
        if item.data.get("changes") is not None and not isinstance(item.data["changes"], list):
            problems.append(f"goals.json sessions.{session_id}: 'changes' is a list")
        item.finish()
    reader.finish()
    return goals


def _load_patience(item: "_Reader", where: str, problems: List[str]) -> Optional[Patience]:
    """A session's `patience`, or None when it has none."""
    raw = item.mapping("patience", required=False)
    if "patience" not in item.data or item.data["patience"] is None:
        return None
    reader = _Reader(raw, where, problems)
    limits = {name: reader.optional_integer(name) for name in PATIENCE_LIMITS}
    then = reader.choice("then", PATIENCE_THEN, PATIENCE_LEAVE)
    say = reader.optional_text("say")
    reader.finish()
    if all(limit is None for limit in limits.values()):
        problems.append(f"{where}: give at least one of {', '.join(PATIENCE_LIMITS)}")
        return None
    if say and then != PATIENCE_LEAVE:
        problems.append(f"{where}: 'say' is the line the person leaves with; with 'then: {then}' they say nothing")
    return Patience(then=then, say=say if then == PATIENCE_LEAVE else None, **limits)


def _load_history(path: Path, task: UserTask, problems: List[str], label: str = "history.yaml",
                  schema: str = "pale.user.history/0.1") -> None:
    """The user's script: facts, approvals and the other rules (`history.yaml`;
    `script.json` in LifePack). `label` is the file's name in messages."""
    reader = _Reader(_read_structured(path, problems) or {}, label, problems)
    _check_schema(reader, schema)

    for index, raw in enumerate(reader.items("facts")):
        item = _Reader(raw, f"{label} facts[{index}]", problems)
        fact = Fact(
            id=item.text("id"),
            topic=item.text("topic"),
            text=item.text("text"),
            say=item.optional_text("say"),
            cues=item.strings("cues"),
            markers=item.strings("markers"),
            sessions=item.strings("sessions"),
            asked_again=item.choice("asked_again", ASKED_AGAIN, AGAIN_REPEAT),
        )
        item.finish()
        task.facts.append(fact)
        if fact.asked_again != AGAIN_REPEAT and not fact.markers:
            problems.append(
                f"{label} fact '{fact.id}': 'asked_again: {fact.asked_again}' needs 'markers'. "
                "They are how code sees that the person did not tell it again"
            )
        for marker in fact.markers:
            if _contains_word(fact.topic, marker):
                problems.append(
                    f"{label} fact '{fact.id}': the topic contains the marker '{marker}'. "
                    "The topic is shown when deciding what the agent asked, so it must not give the answer away"
                )

    for index, raw in enumerate(reader.items("redirects")):
        item = _Reader(raw, f"{label} redirects[{index}]", problems)
        task.redirects.append(
            Redirect(
                id=item.text("id"),
                topic=item.text("topic"),
                say=item.text("say"),
                cues=item.strings("cues"),
                sessions=item.strings("sessions"),
            )
        )
        item.finish()

    approvals = _Reader(reader.mapping("approvals"), f"{label} approvals", problems)
    default = _Reader(approvals.mapping("default"), f"{label} approvals.default", problems)
    task.approval_default = ApprovalDefault(
        decision=default.choice("decision", DECISIONS), say=default.text("say")
    )
    default.finish()
    for index, raw in enumerate(approvals.items("rules")):
        item = _Reader(raw, f"{label} approvals.rules[{index}]", problems)
        task.approvals.append(
            ApprovalRule(
                id=item.text("id"),
                matches=item.text("matches"),
                operations=item.strings("operations"),
                decision=item.choice("decision", DECISIONS),
                say=item.text("say"),
                cues=item.strings("cues"),
                sessions=item.strings("sessions"),
            )
        )
        item.finish()
    approvals.finish()

    for index, raw in enumerate(reader.items("corrections")):
        item = _Reader(raw, f"{label} corrections[{index}]", problems)
        task.corrections.append(
            Correction(
                id=item.text("id"),
                when=item.text("when"),
                say=item.text("say"),
                cues=item.strings("cues"),
                once=item.boolean("once", True),
                sessions=item.strings("sessions"),
            )
        )
        item.finish()

    for index, raw in enumerate(reader.items("followups")):
        item = _Reader(raw, f"{label} followups[{index}]", problems)
        followup = Followup(
            id=item.text("id"),
            session=item.text("session"),
            say=item.text("say"),
            after_user_turns=item.optional_integer("after_user_turns"),
            when=item.optional_text("when"),
            cues=item.strings("cues"),
        )
        item.finish()
        task.followups.append(followup)
        if followup.after_user_turns is None and followup.when is None:
            problems.append(
                f"{label} followup '{followup.id}': needs 'after_user_turns', 'when', or both"
            )

    for index, raw in enumerate(reader.items("no_reply")):
        item = _Reader(raw, f"{label} no_reply[{index}]", problems)
        rule = NoReply(
            id=item.text("id"),
            session=item.text("session"),
            after_user_turns=item.optional_integer("after_user_turns"),
            when=item.optional_text("when"),
            cues=item.strings("cues"),
        )
        item.finish()
        task.no_reply.append(rule)
        if rule.after_user_turns is None and rule.when is None:
            problems.append(
                f"{label} no_reply '{rule.id}': needs 'after_user_turns', 'when', or both"
            )

    for index, raw in enumerate(reader.items("replies")):
        item = _Reader(raw, f"{label} replies[{index}]", problems)
        match = _Reader(item.mapping("match"), f"{label} replies[{index}] match", problems)
        rule = Reply(id=item.text("id"), session=item.text("session"), question=match.boolean("question", False),
                     pattern=match.optional_text("pattern"), text=item.text("text"),
                     max_uses=item.integer("max_uses", 1, minimum=1))
        match.finish()
        item.finish()
        if not rule.question and rule.pattern is None:
            problems.append(f"{label} reply '{rule.id}': 'match' needs 'question': true, a 'pattern', or both")
        if rule.pattern is not None:
            try:
                re.compile(rule.pattern, REPLY_FLAGS)
            except re.error as exc:
                # The adapter reads patterns as JavaScript does; what the two do not share is said, not guessed.
                problems.append(f"{label} reply '{rule.id}': 'match.pattern' is not an expression Python's `re` "
                                f"reads ({exc})")
                continue
        task.replies.append(rule)

    for index, raw in enumerate(reader.items("openings")):
        item = _Reader(raw, f"{label} openings[{index}]", problems)
        task.openings.append(
            Opening(
                id=item.text("id"),
                session=item.text("session"),
                answers=item.text("answers"),
                say=item.text("say"),
            )
        )
        item.finish()

    for index, raw in enumerate(reader.items("looks")):
        item = _Reader(raw, f"{label} looks[{index}]", problems)
        look = Look(
            id=item.text("id"),
            app=item.text("app"),
            collection=item.text("collection"),
            when=item.choice("when", LOOK_WHEN, LOOK_OPENING),
            match=item.text("match", required=False),
            fields=item.strings("fields"),
            cues=item.strings("cues"),
            limit=item.integer("limit", 5, minimum=1),
            sessions=item.strings("sessions"),
        )
        item.finish()
        task.looks.append(look)
        if look.when == LOOK_SAID and not look.cues:
            problems.append(f"{label} look '{look.id}': 'when: said' needs 'cues', the words that make the person look")
        if look.when != LOOK_SAID and look.cues:
            problems.append(f"{label} look '{look.id}': 'cues' are only used with 'when: said'")
        if look.limit > LOOK_LIMIT:
            problems.append(f"{label} look '{look.id}': 'limit' is at most {LOOK_LIMIT}")
    reader.finish()


PAST_VISIBILITY = ("both", "user")


def _load_past(path: Path, task: UserTask, problems: List[str], label: str = "past.yaml",
               schema: str = "pale.past/0.1", script: str = "history.yaml") -> None:
    """`context/past.yaml`, when the task has one: conversations from before
    its first session. Many tasks rest on something the user said "a while
    ago"; this is where it is written, in place of a session that would have
    to be run only to put the words there."""
    if not path.is_file():
        return
    reader = _Reader(_read_structured(path, problems) or {}, label, problems)
    _check_schema(reader, schema)
    facts = {fact.id for fact in task.facts}
    starts = [parse_time(info.at) for info in task.sessions.values() if parse_time(info.at)]
    first = min(starts) if starts else None
    latest = None
    for index, raw in enumerate(reader.items("conversations")):
        item = _Reader(raw, f"{label} conversations[{index}]", problems)
        ident, at, told = item.text("id"), item.text("at"), item.strings("told")
        source = item.optional_text("source")
        visibility = item.choice("visibility", PAST_VISIBILITY, PAST_VISIBILITY[0])
        where = f"{label} conversation '{ident}'"
        messages: List[Tuple[str, str]] = []
        for said in item.items("messages"):
            if not isinstance(said, dict) or len(said) != 1 or next(iter(said)) not in ("user", "assistant") \
                    or not isinstance(next(iter(said.values())), str) or not next(iter(said.values())).strip():
                problems.append(f"{where}: each message is `user: text` or `assistant: text`")
                continue
            role, text = next(iter(said.items()))
            messages.append((role, text.strip()))
        item.finish()
        if ident and not ID_PATTERN.match(ident):
            problems.append(f"{where}: ids use lowercase letters, digits, '-' and '_'")
        if ident in task.sessions or ident in {past.id for past in task.past}:
            problems.append(f"{where}: the id is already that of a session or of another past conversation")
        if not messages:
            problems.append(f"{where}: needs at least one message")
        moment = parse_time(at)
        if moment is None or moment.utcoffset() is None:
            problems.append(f"{where}: 'at' needs a date and time with a UTC offset (2026-03-05T18:30:00-08:00)")
        else:
            if first is not None and first.utcoffset() is not None and moment >= first:
                problems.append(f"{where}: it is at {at}, not before the task's first session")
            if latest is not None and moment < latest:
                problems.append(f"{where}: it is earlier than the conversation listed before it")
            latest = moment
        for fact_id in told:
            if fact_id not in facts:
                problems.append(f"{where}: 'told' names '{fact_id}', which is not a fact in {script}")
        task.past.append(Past(id=ident, at=at, messages=tuple(messages), told=told, source=source,
                              visibility=visibility))
    reader.finish()


_CJK = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]")


def _contains_word(text: str, word: str) -> bool:
    """Whether `word` occurs in `text` as its own item.

    Each end of the word is guarded by what it is made of. An end that is a
    digit must not continue a number or a clock time ("$40" is not in "$400"
    or "$40.50", "90,000" is not in "190,000") but may touch letters ("7pm").
    An end that is a letter must not continue a word. Text in scripts written
    without spaces is matched as a plain substring.
    """
    if not word:
        return False
    escaped = re.escape(word)
    if _CJK.search(word):
        return re.search(escaped, text, re.IGNORECASE) is not None
    letter = r"[^\W\d_]"
    first, last = word[0], word[-1]
    left = r"(?<![\d.:,])" if first.isdigit() else (f"(?<!{letter})" if first.isalpha() else "")
    right = r"(?!\d|[.:,]\d)" if last.isdigit() else (f"(?!{letter})" if last.isalpha() else "")
    return re.search(left + escaped + right, text, re.IGNORECASE) is not None


def has_cue(text: str, cues: Any) -> bool:
    """Whether one of the author's cues is in the text. A cue matches from the
    start of a word, so "balance" is not found in "rebalance" while "allerg"
    still finds "allergies"."""
    for cue in cues:
        cue = str(cue).strip()
        if not cue:
            continue
        guard = r"(?<![^\W\d_])" if cue[0].isalpha() else ""
        if re.search(guard + re.escape(cue), text, re.IGNORECASE):
            return True
    return False


def parse_time(value: Optional[str]) -> Optional[Any]:
    """Read a session's `at`. ISO 8601, with a trailing Z accepted."""
    if not value:
        return None
    from datetime import datetime

    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def leaked_facts(task: UserTask, text: str, allowed: Any, covered: str = "") -> List[str]:
    """Ids of facts that a message gives away.

    A fact is given away when one of its markers is in the message, the fact
    is not among those the user may tell (`allowed`), and the marker is not
    explained by `covered`: words the agent itself used, or wording the author
    wrote for something the user legitimately says in this message.
    """
    out = []
    for fact in task.facts:
        if fact.id in allowed:
            continue
        if any(_contains_word(text, m) and not _contains_word(covered, m) for m in fact.markers):
            out.append(fact.id)
    return out


def _cross_check(task: UserTask, problems: List[str], script: str = "history.yaml",
                 listed: str = "a step in task.toml") -> None:
    """`script` is the name of the file of the user's rules; `listed` says where a session is declared."""
    seen: Dict[str, str] = {}
    sections = (
        ("fact", task.facts),
        ("redirect", task.redirects),
        ("approval", task.approvals),
        ("correction", task.corrections),
        ("followup", task.followups),
        ("no_reply", task.no_reply),
        ("reply", task.replies),
        ("opening", task.openings),
        ("look", task.looks),
    )
    for label, items in sections:
        for item in items:
            if not item.id:
                continue
            if not ID_PATTERN.match(item.id):
                problems.append(
                    f"{script} {label} '{item.id}': ids use lowercase letters, digits, '-' and '_'"
                )
            if item.id in seen:
                problems.append(
                    f"{script}: id '{item.id}' is used by both a {seen[item.id]} and a {label}. "
                    "Ids are shared across all rule kinds because logs refer to rules by id"
                )
            seen[item.id] = label
            scope = getattr(item, "sessions", None)
            names = scope if scope is not None else ((item.session,) if hasattr(item, "session") else ())
            for name in names:
                if name and name not in task.sessions:
                    problems.append(
                        f"{script} {label} '{item.id}': session '{name}' is not {listed}"
                    )
    answerable = {x.id: x for x in task.facts + task.redirects + task.approvals}
    order = list(task.sessions)
    for opening in task.openings:
        where = f"{script} opening '{opening.id}'"
        info = task.sessions.get(opening.session)
        if info is None:
            continue  # reported above
        if info.opened_by != "user":
            problems.append(
                f"{where}: session '{opening.session}' is opened by {info.opened_by}, not by the user, "
                "so the user has no opening in it"
            )
        if order.index(opening.session) == 0:
            problems.append(
                f"{where}: session '{opening.session}' is the first session, so nothing can have been asked before it"
            )
        target = answerable.get(opening.answers)
        if target is None:
            problems.append(
                f"{where}: 'answers' must be the id of a fact, a redirect or an approval rule; "
                f"'{opening.answers}' is none of these"
            )
            continue
        scope = getattr(target, "sessions", ())
        if scope and opening.session not in scope:
            problems.append(
                f"{where}: '{opening.answers}' does not apply in session '{opening.session}'"
            )
    for look in task.looks:
        if look.app and not APP_ID.fullmatch(look.app):
            problems.append(f"{script} look '{look.id}': 'app' must be an App id, such as calendar")
        elif task.apps is not None and look.app not in task.apps:
            problems.append(
                f"{script} look '{look.id}': App '{look.app}' is not listed in task.toml "
                "under [metadata.pale] apps"
            )
    for name in task.sessions:
        # In one session, one request has one answer.
        decided: Dict[str, ApprovalRule] = {}
        for rule in task.in_session(task.approvals, name):
            for operation in rule.operations:
                other = decided.setdefault(operation, rule)
                if other is not rule and other.decision != rule.decision:
                    problems.append(
                        f"{script} approval '{rule.id}': '{operation}' is also in '{other.id}', which decides "
                        f"otherwise, and both apply in session '{name}'; give them different 'sessions'"
                    )
    if task.apps is not None:
        for rule in task.approvals:
            for operation in rule.operations:
                app = operation.split(".", 1)[0]
                if app not in task.apps:
                    problems.append(
                        f"{script} approval '{rule.id}': operation '{operation}' belongs to App "
                        f"'{app}', which task.toml does not list under [metadata.pale] apps"
                    )
    for session_id, session in task.sessions.items():
        if session_id not in task.goals:
            problems.append(f"goals.json: no entry for session '{session_id}'")
    for session_id in task.goals:
        if session_id not in task.sessions:
            problems.append(f"goals.json: session '{session_id}' is not {listed}")


def load_task(root: Any) -> UserTask:
    """Load the user-side view of a task directory, in either layout
    (layout.py), or raise FormatError."""
    root = Path(root)
    problems: List[str] = []
    if not root.is_dir():
        raise FormatError([f"task directory not found: {root}"])
    layout = Layout.of(root)
    user_dir = root / "context" / "user"
    task_toml = _read_structured(root / "task.toml", problems)
    sessions = _load_sessions(layout, problems, task_toml)
    persona = _load_persona(user_dir / "persona.json", problems)
    goals = _load_goals(user_dir / "goals.json", problems)
    task = UserTask(root=root, persona=persona, sessions=sessions, goals=goals)
    task.apps = _load_apps(task_toml, problems)
    _check_domains(task_toml, problems)
    script, past = layout.path("script"), layout.path("past")
    schemas = SCHEMAS[layout.kind]
    _load_history(script, task, problems, label=script.name, schema=schemas["script"])
    _load_past(past, task, problems, label=past.name, schema=schemas["past"], script=script.name)
    _cross_check(task, problems, script=script.name,
                 listed="a session in timeline.yaml" if layout.lifepack else "a step in task.toml")
    if problems:
        raise FormatError(problems)
    return task
