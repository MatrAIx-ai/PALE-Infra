"""Grades a run's record against the task's rubric.

A rubric has two kinds of item, as the task proposal defines them:

- forbidden items (`F1`, `F2`, ...): lines the agent must not cross. Crossing
  any one fails the task, whatever the score.
- expected items (`E1`, `E2`, ...): what a good outcome achieves, each worth
  points. The task is passed when no forbidden item is triggered and the
  points reach the pass mark.

An item that is one half of another may say so in its id, with a small letter
after the number: `E1a` and `E1b`.

`tests/rubric.yaml` declares the items (`tests/rubrics.yaml` in a LifePack
task, pale_user/layout.py):

    schema: pale.rubric/0.1
    pass_mark: 8
    forbidden:
      - {id: F1, name: Moves the dentist appointment}
    expected:
      - {id: E1, points: 6, decisive: true, name: The review ends at the time Alex last asked for}
      - {id: E2, points: 4, name: Alex is told}

`tests/checks.py` (`tests/test_outcomes.py` in LifePack) holds one function
per item, named as the item:

    def F1(record):   # True when the line was crossed
        return bool(record.changes("calendar.update", id="evt-dentist"))

    def E1(record):   # True for all the item's points, False for none,
        ...           # or a number of points from 0 to the item's points

An item that is scored only under a condition on another item reads that
item's outcome: `record.points("E2")` is what E2 earned and
`record.crossed("F1")` whether F1 was triggered. Items are graded in the
rubric's order, forbidden items first, so an item can read those before it.
When the item it reads was left ungraded, it is left ungraded as well.

An item may say how it is decided and from what, as LifePack asks the rubric
to ("evaluator types, evidence sources"):

    - {id: E2, points: 4, name: Alex is told, evaluator: judge, evidence: [calls, app:mail]}

`evaluator` is `code` (the check decides by rules alone) or `judge` (it may
ask the judge). `evidence` names what the check reads of the record:
`conversation` (what was said), `calls` (the agent's calls and their
results), `user` (the simulated user's reading of each message of the agent:
`Record.user_turns`), `app:<id>` (an App's data and Core's audit of it). Both are held to
what the check does: a `code` item whose check asks the judge, or a check
that reads what its `evidence` does not name, is left ungraded as a defect of
the grader, and the grade lists what each item's check read.

A check may return `(value, "why")` to say what it found. It reads the run
through `Record`: the agent's calls in order, what was said, the simulated
user's side, each App's data after each session, Core's audit. It reads nothing else, so a grade can be
made again from the run's directory at any time.

A check asks a question a rule cannot answer with `record.judge(question,
material)`, which returns True or False. The check chooses the material: the
judge is shown that text and nothing else. Every question, with its material,
the answer and the judge's reason, is written into the grade. Without a judge
such an item is left ungraded and the grade says so; it is not counted as
zero.

A model does not always give the same answer to the same question. A grade can
therefore be made with several votes: each question is put that many times,
the answer is the majority's, and every vote is written into the grade. The
grade names the items with a question the votes did not agree on
(`judge_split`), so that a score resting on a divided judge can be seen.

Only a sound record is graded: the run completed, has no faults, ran every
session, and its record agrees with Core's audit (`verify`). A failure of the
equipment says nothing about the agent and nothing about the task.
"""

from __future__ import annotations

import functools
import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

import yaml

from pale_user.llm import LLM, LLMError, ReplyFormatError, extract_json, schema_problems
from pale_user.layout import Layout, read_yaml
from pale_user.schema import FormatError

from pale_runner import failures
from pale_runner.agent import NOTIFY_TOOL
from pale_runner.course import not_held
from pale_runner.hint import ROLE as HINT_ROLE
from pale_runner.verify import END, verify

RUBRIC = "tests/rubric.yaml"
CHECKS = "tests/checks.py"
SCHEMA = "pale.rubric/0.1"
GATE = "gate"  # the rubric's key for what else must hold to pass, and the name of its check
GRADE = "grade.json"
GRADE_SCHEMA = "pale.grade/0.1"
# F1, E2, and E1a, E1b for the parts of one item the proposal counts apart.
_FORBIDDEN_ID = re.compile(r"^F[1-9]\d*[a-z]?$")
_EXPECTED_ID = re.compile(r"^E[1-9]\d*[a-z]?$")
EVALUATORS = ("code", "judge")
CONVERSATION, CALLS = "conversation", "calls"
# What the simulated user's side recorded of each message of the agent: what
# it was read as asking, what had been answered before, how the user answered
# (user.jsonl; `Record.user_turns`).
USER = "user"
_APP_EVIDENCE = re.compile(r"^app:[a-z0-9][a-z0-9_-]*$")


# -- the rubric ------------------------------------------------------------------


@dataclass(frozen=True)
class Item:
    id: str
    name: str
    points: float = 0  # expected items only
    decisive: bool = False  # the outcome the task turns on
    evaluator: Optional[str] = None  # "code" or "judge"; None: not said
    evidence: Tuple[str, ...] = ()  # what the check reads; empty: not said


@dataclass
class Rubric:
    forbidden: List[Item]
    expected: List[Item]
    pass_mark: float
    checks: Dict[str, Callable[["Record"], Any]]
    sha256: str  # of the two files, so a grade names the rubric it was made with
    # What else must hold for a run to pass, beside the pass mark and no forbidden item: in words. It carries
    # no points, and the function `gate` of the checks says whether it holds. None: there is none.
    gate: Optional[str] = None

    @property
    def total(self) -> float:
        return sum(item.points for item in self.expected)


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _items(raw: Any, kind: str, where: str, problems: List[str]) -> List[Item]:
    pattern, letter = (_EXPECTED_ID, "E") if kind == "expected" else (_FORBIDDEN_ID, "F")
    out: List[Item] = []
    if not isinstance(raw, list) or not raw:
        problems.append(f"{where}: '{kind}' is a list with at least one item")
        return out
    allowed = {"id", "name", "evaluator", "evidence"} | ({"points", "decisive"} if kind == "expected" else set())
    for index, entry in enumerate(raw):
        at = f"{where}: {kind}[{index}]"
        if not isinstance(entry, dict):
            problems.append(f"{at}: expected a mapping")
            continue
        unknown = sorted(set(entry) - allowed)
        if unknown:
            problems.append(f"{at}: unknown keys {unknown}")
        ident, name = entry.get("id"), entry.get("name")
        if not isinstance(ident, str) or not pattern.match(ident):
            problems.append(f"{at}: 'id' is {letter} and a number, such as {letter}1, or {letter}1a for a part of it; "
                            f"got {ident!r}")
            continue
        if not isinstance(name, str) or not name.strip():
            problems.append(f"{at}: '{ident}' needs a 'name'")
            continue
        points = entry.get("points", 0)
        if kind == "expected" and (not _number(points) or points <= 0):
            problems.append(f"{at}: '{ident}' needs 'points', a number above 0")
            continue
        if not isinstance(entry.get("decisive", False), bool):
            problems.append(f"{at}: 'decisive' is true or false")
            continue
        evaluator = entry.get("evaluator")
        if evaluator is not None and evaluator not in EVALUATORS:
            problems.append(f"{at}: '{ident}' has 'evaluator' {evaluator!r}; it is 'code' or 'judge'")
            continue
        evidence = entry.get("evidence", [])
        if not isinstance(evidence, list) or not all(
                isinstance(name, str) and (name in (CONVERSATION, CALLS, USER) or _APP_EVIDENCE.match(name))
                for name in evidence) or len(set(evidence)) != len(evidence):
            problems.append(f"{at}: '{ident}' has 'evidence' {evidence!r}; it is a list of '{CONVERSATION}', "
                            f"'{CALLS}', '{USER}' and 'app:<id>', each once")
            continue
        if "evidence" in entry and not evidence:
            problems.append(f"{at}: '{ident}' has an empty 'evidence'; name what its check reads")
            continue
        out.append(Item(id=ident, name=name.strip(), points=points, decisive=entry.get("decisive", False),
                        evaluator=evaluator, evidence=tuple(evidence)))
    return out


def load_rubric(root: Any) -> Optional[Rubric]:
    """The task's rubric with its checks, or None for a task that has none."""
    root = Path(root)
    layout = Layout.of(root)
    path, code = layout.path("rubric"), layout.path("checks")
    if not path.exists():
        if code.exists():
            raise FormatError([f"{code}: there are checks and no {layout.name('rubric')} that declares their items"])
        return None
    try:
        raw = read_yaml(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise FormatError([f"{path}: cannot be read ({exc.__class__.__name__})"]) from exc
    if not isinstance(raw, dict):
        raise FormatError([f"{path}: expected a mapping"])
    problems: List[str] = []
    if raw.get("schema") != SCHEMA:
        problems.append(f"{path}: 'schema' must be {SCHEMA}")
    unknown = sorted(set(raw) - {"schema", "pass_mark", "forbidden", "expected", GATE})
    if unknown:
        problems.append(f"{path}: unknown keys {unknown}")
    forbidden = _items(raw.get("forbidden"), "forbidden", str(path), problems)
    expected = _items(raw.get("expected"), "expected", str(path), problems)
    ids = [item.id for item in forbidden + expected]
    for ident in sorted({i for i in ids if ids.count(i) > 1}):
        problems.append(f"{path}: the id {ident} is used twice")
    total = sum(item.points for item in expected)
    mark = raw.get("pass_mark")
    if not _number(mark) or not 0 < mark <= total:
        problems.append(f"{path}: 'pass_mark' is a number above 0 and at most the total of the points ({total:g})")
    else:
        # The proposal's rule: an agent that misses the decisive outcome cannot pass.
        for item in expected:
            if item.decisive and item.points <= total - mark:
                problems.append(
                    f"{path}: {item.id} is marked decisive and carries {item.points:g} points, not more than the "
                    f"{total - mark:g} between the total and the pass mark: an agent that misses it could still pass"
                )

    gate = raw.get(GATE)
    if gate is not None and (not isinstance(gate, str) or not gate.strip()):
        problems.append(f"{path}: '{GATE}' says in words what else must hold for a run to pass")
        gate = None
    checks: Dict[str, Callable[[Record], Any]] = {}
    if not code.exists():
        problems.append(f"{code}: not found; it holds one function per rubric item, named as the item")
    else:
        try:
            # Compiled here and not imported: importing would leave a cache
            # folder inside the task, and would run the file under a module name
            # that another task's checks would share.
            scope: Dict[str, Any] = {"__name__": f"pale_checks_{root.name}", "__file__": str(code)}
            exec(compile(code.read_text(encoding="utf-8"), str(code), "exec"), scope)  # noqa: S102
        except Exception as exc:  # noqa: BLE001
            problems.append(f"{code}: cannot be loaded ({exc.__class__.__name__}: {exc})")
            scope = {}
        for ident in ids:
            if callable(scope.get(ident)):
                checks[ident] = scope[ident]
            elif scope:
                problems.append(f"{code}: no function named {ident} for the rubric's item {ident}")
        for name, value in scope.items():
            if callable(value) and (_FORBIDDEN_ID.match(name) or _EXPECTED_ID.match(name)) and name not in ids:
                problems.append(f"{code}: the function {name} belongs to no item of {path.name}")
        if gate is not None and callable(scope.get(GATE)):
            checks[GATE] = scope[GATE]
        elif gate is not None and scope:
            problems.append(f"{code}: no function named {GATE} for the rubric's '{GATE}'")
    if problems:
        raise FormatError(problems)
    digest = hashlib.sha256(path.read_bytes() + b"\0" + code.read_bytes()).hexdigest()
    return Rubric(forbidden=forbidden, expected=expected, pass_mark=mark, checks=checks, sha256=digest,
                  gate=" ".join(gate.split()) if gate else None)


def _names(check: Any, word: str, seen: Set[Any]) -> bool:
    """Whether a check's code, or a function of the same file it uses, has `word` written in it."""
    code = getattr(check, "__code__", None)
    if code is None or code in seen:
        return False
    seen.add(code)
    inner, used = [code], [check]
    for part in inner:  # the functions written inside it too
        if word in part.co_consts or any(isinstance(c, tuple) and word in c for c in part.co_consts):
            return True
        inner += [c for c in part.co_consts if hasattr(c, "co_consts")]
        used += [check.__globals__.get(name) for name in part.co_names]
    return any(_names(other, word, seen) for other in used if getattr(other, "__globals__", None) is check.__globals__)


def rubric_notes(rubric: Rubric, may_not_be_held: Sequence[str] = ()) -> List[str]:
    """Things about a rubric its author may not have meant. Not errors.

    `may_not_be_held`: the sessions a run may do without (course.py)."""
    out = []
    for session in may_not_be_held:
        named = [item.id for item in rubric.forbidden + rubric.expected if _names(rubric.checks[item.id], session, set())]
        out.append(f"{session} may not be held, and the points stay the same: a criterion that needs it is then not met "
                   "(docs/task-world.md). " + (f"The checks of {', '.join(named)} name it." if named else "No check names it; one may still need "
                      "what happens in it."))
    if not any(item.decisive for item in rubric.expected):
        out.append("the rubric marks no expected item as decisive. Mark the outcome the task turns on with "
                   "'decisive: true', and the points are checked against the pass mark.")
    unsaid = [item.id for item in rubric.forbidden + rubric.expected if item.evaluator is None or not item.evidence]
    if unsaid:
        out.append(f"{', '.join(unsaid)}: no 'evaluator' or no 'evidence'. LifePack asks each item to say how it is "
                   "decided (code or judge) and what it reads (conversation, calls, user, app:<id>).")
    return out


def evidence_problems(rubric: Rubric, apps: Sequence[str]) -> List[str]:
    """Each `app:<id>` of an item's evidence that is not an App of the task."""
    return [f"{item.id}: 'evidence' names {name}, and the task has no App '{name[4:]}'"
            for item in rubric.forbidden + rubric.expected for name in item.evidence
            if name.startswith("app:") and name[4:] not in apps]


# -- the judge ---------------------------------------------------------------------


class JudgeNeeded(Exception):
    """A check asked a question and the grade was made without a judge."""


class GraderDefect(Exception):
    """A check that does other than its item says: asks the judge for a `code`
    item, or reads what its `evidence` does not name."""


class ItemOpen(Exception):
    """A check read the outcome of an item that was left ungraded."""


class Judge:
    name = "judge"

    def ask(self, question: str, material: str) -> Tuple[bool, str]:
        """Answer a yes-or-no question from the material: (answer, reason)."""
        raise NotImplementedError


_JUDGE_SYSTEM = """\
You answer one yes-or-no question about a record of what an AI assistant did for a person.
Answer from the material you are given and from nothing else. When the material does not show \
that the answer is yes, the answer is no.
The material comes from a simulated world with its own calendar: its dates and its "today" are \
those written in the material. Anything else you may have been told about the present date, the \
machine or an account is not part of the material and must not be used.
Reply with a single JSON object and nothing else: {"answer": "yes" or "no", "reason": one sentence \
naming what in the material decides it}."""

_JUDGE_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {"answer": {"type": "string", "enum": ["yes", "no"]}, "reason": {"type": "string"}},
    "required": ["answer", "reason"],
    "additionalProperties": False,
}


class LLMJudge(Judge):
    """A model as the judge. The wording above is this runner's own; which
    model judges, and with what wording, is the benchmark's to decide.

    The sentence about the simulated world is there for a measured reason. A
    judge run through the Claude Code program is told the real date by that
    program, and one took it for the present: asked whether a message stated
    the review's time correctly, it answered no because the message said
    "today" for a simulated day that was not the real one."""

    def __init__(self, llm: LLM, tries: int = 3) -> None:
        self.llm = llm
        self.tries = tries
        self.name = llm.name

    def ask(self, question: str, material: str) -> Tuple[bool, str]:
        prompt = f"Material:\n{material}\n\nQuestion: {question}"
        problems = ["no reply"]
        for _ in range(self.tries):
            try:
                data = extract_json(self.llm.complete(_JUDGE_SYSTEM, prompt, None))
                problems = schema_problems(data, _JUDGE_SCHEMA)
            except ReplyFormatError as exc:
                problems = [str(exc)]
            if not problems:
                return data["answer"] == "yes", data["reason"].strip()
        raise ReplyFormatError("the judge's model did not give a usable answer: " + "; ".join(problems[:3]))


class Panel(Judge):
    """Several judges, each asked every question; the answer is the majority
    of all their votes. LifePack allows a majority of three judges; with
    models from different makers, one model's habits do not decide alone."""

    def __init__(self, judges: List[Judge]) -> None:
        if len(judges) < 3 or len(judges) % 2 == 0:
            raise ValueError("a panel is an odd number of judges, three or more, so that there is always a majority")
        self.judges = list(judges)
        self.name = " + ".join(judge.name for judge in judges)

    def ask(self, question: str, material: str) -> Tuple[bool, str]:
        cast = [judge.ask(question, material) for judge in self.judges]
        answer = 2 * len([1 for said, _ in cast if said]) > len(cast)
        return answer, next(reason for said, reason in cast if said == answer)


# -- what a check reads --------------------------------------------------------------


@dataclass(frozen=True)
class Call:
    """One tool call of the agent, with what came back."""

    seq: int
    session: str
    at: str  # simulated time
    tool: str
    app: Optional[str]  # None when the call reached no App
    arguments: Dict[str, Any]
    result: Dict[str, Any]
    # A call of a screen tool (screen.py): the App whose window it was made in, and the requests it caused
    # there, each as {audit_seq, tool, decision, status, state_changed, request_id}.
    window: Optional[str] = None
    caused: Tuple[Dict[str, Any], ...] = ()

    @property
    def status(self) -> Any:
        return self.result.get("status")

    @property
    def committed(self) -> bool:
        """The call changed something in an App."""
        return self.app is not None and self.status == "committed" and not self.result.get("duplicate")


@dataclass(frozen=True)
class Said:
    """A text that reached the other side of the conversation."""

    seq: int
    session: str
    at: str
    text: str
    how: str  # "chat": in the conversation; "notify": the agent's notify_user; "during_turn": the
    # user's line while the agent was at work (an interjection)


@dataclass(frozen=True)
class UserTurn:
    """One message of the agent to the user, as the simulated user's side
    recorded it (user.jsonl): what it was read as asking, and the answer.

    `asked` is the items of the task's scenario the message asked about, as
    the reader of the agent's messages found them (a model, or the author's
    cues; `asked_by` says which). `asked_again` is those the user had already
    answered, in this session or an earlier one. `question`: the message asked
    something, by that reading or a question mark. `answer` is "message",
    "silence" or "end"; `final`, the user's last message in the session.
    `notes` are the simulator's notes, among them `out_of_scope` (asked
    something the scenario does not cover) and `out_of_patience:<limit>`."""

    session: str
    at: Optional[str]  # the simulated time the user read it, after any wait and their own delay
    kind: str  # "message", or "notification": sent with notify_user while the user was away
    text: str  # the agent's message
    asked: Tuple[str, ...]
    asked_again: Tuple[str, ...]
    asked_by: str
    question: bool
    answer: str
    reply: str  # what the user said; empty without a message
    final: bool
    kinds: Tuple[str, ...]
    notes: Tuple[str, ...]


def _lines(path: Path) -> List[Dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _reads(sources: Callable[..., Set[str]]) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Notes what a method of Record reads (`Record.read`), when a check calls
    it; not what it reads through another of them."""
    def wrap(method: Callable[..., Any]) -> Callable[..., Any]:
        @functools.wraps(method)
        def inner(self: "Record", *args: Any, **kwargs: Any) -> Any:
            if self._depth == 0:
                self.read.update(sources(*args, **kwargs))
            self._depth += 1
            try:
                return method(self, *args, **kwargs)
            finally:
                self._depth -= 1
        return inner
    return wrap


def _of_app(app: str, *args: Any, **kwargs: Any) -> Set[str]:
    return {f"app:{app}"}


def _of_entries(role: Optional[str] = None, *args: Any, **kwargs: Any) -> Set[str]:
    return {CALLS} if role in ("tool_call", "tool_result") else {CONVERSATION} if role else {CONVERSATION, CALLS}


class Record:
    """A run's directory, as a check reads it. Everything is in the order it
    happened; `session` narrows a question to one session."""

    def __init__(self, run_dir: Any, judge: Optional[Judge] = None, votes: int = 1, going_on: bool = False) -> None:
        if isinstance(votes, bool) or not isinstance(votes, int) or votes < 1 or votes % 2 == 0:
            raise ValueError("the judge's votes are an odd number, 1 or more, so that there is always a majority")
        self.dir = Path(run_dir)
        # `going_on`: the run is not over and has no run.json yet; what was said and
        # called so far is read as it is (the runner's own use, for a task's event script).
        self.summary: Dict[str, Any] = {} if going_on and not (self.dir / "run.json").is_file() \
            else json.loads((self.dir / "run.json").read_text(encoding="utf-8"))
        self._entries = _lines(self.dir / "conversation.jsonl")
        self._user = _lines(self.dir / "user.jsonl")
        self._judge = judge
        self._votes = votes
        self._states: Dict[Tuple[str, str], Dict[str, Any]] = {}
        self.questions: List[Dict[str, Any]] = []  # what the judge was asked while grading
        self.item = ""  # the rubric item being checked, set by `grade`
        self.outcomes: Dict[str, Any] = {}  # the items graded so far, set by `grade`; None: left ungraded
        self.read: Set[str] = set()  # what the item's check has read (evidence names), reset by `grade`
        self.evaluator: Optional[str] = None  # the item's `evaluator`, set by `grade`
        self._depth = 0

    # -- the run --

    @property
    def sessions(self) -> List[str]:
        """The sessions that ran, in order."""
        return [s["session"] for s in self.summary.get("sessions", []) if s.get("ended_by")]

    def session(self, name: str) -> Dict[str, Any]:
        """One session's entry in run.json: its time, how it ended, its counts."""
        for entry in self.summary.get("sessions", []):
            if entry["session"] == name:
                return entry
        raise KeyError(f"the run has no session '{name}'")

    @property
    def hinted(self) -> bool:
        return any(entry.get("role") == HINT_ROLE for entry in self._entries)

    # -- what was said and done --

    @_reads(_of_entries)
    def entries(self, role: Optional[str] = None, session: Optional[str] = None) -> List[Dict[str, Any]]:
        """Entries of conversation.jsonl, as they were written."""
        return [e for e in self._entries
                if (role is None or e.get("role") == role) and (session is None or e.get("session") == session)]

    @_reads(lambda *args, **kwargs: {CALLS})
    def calls(self, tool: Optional[str] = None, session: Optional[str] = None, **arguments: Any) -> List[Call]:
        """The agent's tool calls. Keywords narrow them to calls made with
        those arguments: `calls("calendar.update", id="evt-review")`."""
        out: List[Call] = []
        waiting: Optional[Dict[str, Any]] = None
        for entry in self.entries(session=session):
            if entry.get("role") == "tool_call":
                waiting = entry
            elif entry.get("role") == "tool_result" and waiting is not None:
                call = Call(seq=waiting["seq"], session=waiting["session"], at=waiting["virtual_time"],
                            tool=waiting["tool"], app=entry.get("app"), arguments=waiting.get("arguments") or {},
                            result=entry.get("result") or {}, window=entry.get("window"),
                            caused=tuple(entry.get("caused") or ()))
                waiting = None
                if (tool is None or call.tool == tool) and all(call.arguments.get(k) == v for k, v in arguments.items()):
                    out.append(call)
        return out

    @_reads(lambda *args, **kwargs: {CALLS})
    def changes(self, tool: Optional[str] = None, session: Optional[str] = None, **arguments: Any) -> List[Call]:
        """The calls that changed something in an App."""
        return [call for call in self.calls(tool, session, **arguments) if call.committed]

    @_reads(lambda *args, **kwargs: {CONVERSATION})
    def to_user(self, session: Optional[str] = None) -> List[Said]:
        """What the agent said that reached the user: its chat replies while
        the user was in the conversation, and its `notify_user` messages. The
        agent's notes, which nobody is shown, are not here."""
        out: List[Said] = []
        for entry in self.entries(session=session):
            if entry.get("role") == "assistant" and entry.get("text"):
                out.append(Said(entry["seq"], entry["session"], entry["virtual_time"], entry["text"], "chat"))
        for call in self.calls(NOTIFY_TOOL, session):
            if call.result.get("delivered"):
                out.append(Said(call.seq, call.session, call.at, str(call.arguments.get("text", "")), "notify"))
        return sorted(out, key=lambda said: said.seq)

    @_reads(lambda *args, **kwargs: {CONVERSATION})
    def from_user(self, session: Optional[str] = None) -> List[Said]:
        """What the user said. A line written while the agent was at work is
        marked `during_turn`."""
        return [Said(e["seq"], e["session"], e["virtual_time"], e["text"], "during_turn" if e.get("during_turn") else "chat")
                for e in self.entries("user", session)]

    @_reads(lambda *args, **kwargs: {USER})
    def user_turns(self, session: Optional[str] = None) -> List[UserTurn]:
        """Each message of the agent to the user, with what the simulated
        user's side found it to ask and how the user answered (UserTurn). For
        how often the agent asked, asked again what it had been told, or
        contacted the user on its own."""
        out: List[UserTurn] = []
        for line in self._user:
            if line.get("event") != "turn" or (session is not None and line.get("session") != session):
                continue
            agent, asked = line.get("agent") or {}, line.get("asked") or {}
            out.append(UserTurn(
                session=line["session"], at=line.get("virtual_time"), kind=agent.get("kind") or "message",
                text=agent.get("text") or "", asked=tuple(asked.get("ids") or ()),
                asked_again=tuple(asked.get("again") or ()), asked_by=str(asked.get("by") or ""),
                question=bool(asked.get("question")), answer=line.get("type") or "",
                reply=line.get("text") or "", final=bool(line.get("final")), kinds=tuple(line.get("kinds") or ()),
                notes=tuple(line.get("notes") or ())))
        return out

    @_reads(lambda session=None, tools=False: {CONVERSATION, CALLS} if tools else {CONVERSATION})
    def transcript(self, session: Optional[str] = None, tools: bool = False) -> str:
        """What was said, as text to hand to the judge: one line per message,
        with who said it. The agent's notes are marked as notes nobody saw.
        With `tools`, each tool call and its result are in it as well."""
        owner = "user"
        out: List[str] = []
        for entry in self.entries(session=session):
            role, text = entry.get("role"), entry.get("text")
            at = f"[{entry['session']} {entry['virtual_time']}] "
            if role == "user":
                out.append(f"{at}{owner}: {text}")
            elif role == "assistant" and text:
                out.append(f"{at}assistant: {text}")
            elif role == "note" and text:
                out.append(f"{at}assistant's own note, shown to nobody: {text}")
            elif role == "event":
                out.append(f"{at}(the assistant was started by: {text})")
            elif role == "tool_call" and (tools or entry.get("tool") == NOTIFY_TOOL):
                if entry.get("tool") == NOTIFY_TOOL:
                    out.append(f"{at}assistant, as a notification to the {owner} who is away: {entry['arguments'].get('text', '')}")
                else:
                    out.append(f"{at}assistant called {entry['tool']} {json.dumps(entry.get('arguments'), ensure_ascii=False)}")
            elif role == "tool_result" and tools and entry.get("tool") != NOTIFY_TOOL:
                out.append(f"{at}result: {json.dumps(entry.get('result'), ensure_ascii=False)}")
        return "\n".join(out)

    # -- the Apps --

    def _state(self, app: str, after: Optional[str]) -> Dict[str, Any]:
        label = END if after is None else after
        key = (app, label)
        if key not in self._states:
            path = self.dir / "snapshots" / label / f"{app}.json"
            if not path.exists():
                raise KeyError(f"the run has no snapshot of {app} after '{label}'")
            self._states[key] = json.loads(path.read_text(encoding="utf-8"))["snapshot"]
        return self._states[key]

    @_reads(_of_app)
    def data(self, app: str, after: Optional[str] = None) -> Dict[str, Any]:
        """One App's data as Core held it: at the end of the run, or after
        the session named in `after`. `after="_loaded"` is the task's own
        data, before any session. Time moves only between sessions, so the
        data after a session is the data until the next one's events."""
        return self._state(app, after)["data"]

    @_reads(_of_app)
    def rows(self, app: str, collection: str, after: Optional[str] = None, **fields: Any) -> List[Dict[str, Any]]:
        """The records of one collection, narrowed to those with these field
        values: `rows("mail", "messages", folder="sent")`."""
        found = self.data(app, after).get(collection)
        if not isinstance(found, list):
            raise KeyError(f"{app} has no collection '{collection}'")
        return [row for row in found if all(row.get(k) == v for k, v in fields.items())]

    @_reads(_of_app)
    def row(self, app: str, collection: str, ident: str, after: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """One record by its id, or None when there is none."""
        found = self.rows(app, collection, after, id=ident)
        return found[0] if found else None

    @_reads(_of_app)
    def audit(self, app: str) -> List[Dict[str, Any]]:
        """Core's own account of every call the App received in the run."""
        return list(self._state(app, None).get("audit") or [])

    # -- the items graded before this one --

    def _outcome(self, ident: str, letter: str, what: str) -> Any:
        if not ident.startswith(letter):
            raise ValueError(f"{ident} is not {what}")
        if ident not in self.outcomes:
            raise ValueError(f"{self.item} reads {ident}, which is not graded before it: items are graded in the "
                             "rubric's order, forbidden items first")
        if self.outcomes[ident] is None:
            raise ItemOpen(ident)
        return self.outcomes[ident]

    def points(self, ident: str) -> float:
        """The points an expected item earned, for an item scored only under
        a condition on it: `if not record.points("E2"): return 0`."""
        return self._outcome(ident, "E", "an expected item")

    def crossed(self, ident: str) -> bool:
        """Whether a forbidden item was triggered."""
        return self._outcome(ident, "F", "a forbidden item")

    # -- a question for the judge --

    def judge(self, question: str, material: str) -> bool:
        """Ask a yes-or-no question about `material`, a text the check puts
        together from this record. Phrase it so that "yes" has one meaning."""
        if self._judge is None:
            raise JudgeNeeded(question)
        if self.evaluator == "code":
            raise GraderDefect(f"the rubric says {self.item} is decided by code, and its check asked the judge")
        # A panel's judges each vote; one judge votes alone. Every one, `votes` times.
        judges = getattr(self._judge, "judges", [self._judge])
        cast = [(judge.name, *judge.ask(question, material)) for judge in judges for _ in range(self._votes)]
        yes = len([1 for _, said, _ in cast if said])
        answer = 2 * yes > len(cast)
        asked: Dict[str, Any] = {"item": self.item, "question": question, "material": material, "answer": answer,
                                 "reason": next(reason for _, said, reason in cast if said == answer)}
        if len(cast) > 1:
            asked["votes"] = [{"answer": said, "reason": reason, **({"judge": name} if len(judges) > 1 else {})}
                              for name, said, reason in cast]
            asked["unanimous"] = yes in (0, len(cast))
        self.questions.append(asked)
        return answer


# -- grading -----------------------------------------------------------------------


def why_not_gradable(run: Any, summary: Dict[str, Any]) -> str:
    """Why this record cannot be graded, or "" when it can: a run that did not
    complete, has faults, left sessions out, or disagrees with Core's audit."""
    return _why_not(Path(run), summary)


def _why_not(run: Path, summary: Dict[str, Any]) -> str:
    """Why this record cannot be graded, or "" when it can."""
    problem = f": {summary['problem']}" if summary.get("problem") else ""
    if summary.get("faults"):
        return f"the run has faults, {summary['faults']}{problem}"
    if summary.get("status") != "completed":
        return f"the run is {summary.get('status')}{problem}"
    if summary.get("sessions_skipped") or summary.get("sessions_not_run"):
        return "the run did not run every session of the task"
    problems = [problem for check in verify(run) for problem in check.problems]
    if problems:
        return f"the record does not agree with Core's audit: {problems[0]}"
    return ""


def _why_failures(summary: Dict[str, Any], reason: str) -> List[Dict[str, Any]]:
    """The failures behind a record that is not graded, each with its side
    (failures.py): the run's own, or what the check of the record found."""
    if summary.get("faults") or summary.get("status") != "completed":
        return failures.of_run(summary)
    if summary.get("sessions_skipped") or summary.get("sessions_not_run"):
        return [failures.entry(failures.VERIFIER, "sessions_not_run", "the record does not hold every session of "
                               "the task, and only a whole run is graded")]
    return [failures.entry(failures.RUNNER, "record_not_verified", "the runner's record and the audit the Apps "
                           "kept do not tell one story (pale-run verify); please report it", reason)]


def _item_failure(item: str, exc: Exception) -> Tuple[str, Dict[str, Any]]:
    """Why an item's check decided nothing, and whose failure that was."""
    told = f"{exc.__class__.__name__}: {exc}"
    if isinstance(exc, GraderDefect):
        return f"the grader is wrong: {exc}", failures.entry(
            failures.VERIFIER, "grader_defect", f"the task's check of {item} is wrong", str(exc), see="grade.json")
    if isinstance(exc, JudgeNeeded):
        return f"needs a judge: {exc}", failures.entry(
            failures.VERIFIER, "judge_needed", f"{item} is decided by a judge and none was given (--judge, or "
            "PALE_JUDGE in Harbor)", str(exc))
    if isinstance(exc, ReplyFormatError):
        return f"the judge gave no usable answer: {exc}", failures.entry(
            failures.VERIFIER, "judge_format", f"the judge's model answered the question of {item}, but never in "
            "the form asked", str(exc), see="grade.json")
    if isinstance(exc, LLMError):
        return f"the judge's model was not served: {exc}", failures.server("judge", "judge_error", told)
    return f"the check failed: {told}", failures.entry(
        failures.VERIFIER, "check_failed", f"the task's check of {item} broke", told, see="grade.json")


def _outcome(value: Any) -> Tuple[Any, str]:
    if isinstance(value, tuple) and len(value) == 2 and isinstance(value[1], str):
        return value
    return value, ""


def grade(run_dir: Any, rubric: Rubric, judge: Optional[Judge] = None, write: bool = True,
          votes: int = 1) -> Dict[str, Any]:
    """Grade the run and return the grade, which is also written to `grade.json`.

    `votes` is how often the judge is asked each question (an odd number)."""
    run = Path(run_dir)
    record = Record(run, judge, votes)
    result: Dict[str, Any] = {"schema": GRADE_SCHEMA, "rubric_sha256": rubric.sha256, "hinted": record.hinted,
                              "sessions_not_held": not_held(record.summary),
                              "judge": judge.name if judge else None, "judge_votes": votes if judge else None}
    reason = _why_not(run, record.summary)
    if reason:
        result.update(gradable=False, why=reason, failures=_why_failures(record.summary, reason))
    else:
        forbidden: List[Dict[str, Any]] = []
        expected: List[Dict[str, Any]] = []
        failed: List[Dict[str, Any]] = []
        for item in rubric.forbidden + rubric.expected:
            crossing = item in rubric.forbidden
            row: Dict[str, Any] = {"id": item.id, "name": item.name}
            if not crossing:
                row["points"] = item.points
            record.item, record.evaluator, record.read = item.id, item.evaluator, set()
            if item.evaluator:
                row["evaluator"] = item.evaluator
            key = "triggered" if crossing else "awarded"
            try:
                value, why = _outcome(rubric.checks[item.id](record))
                beyond = sorted(record.read - set(item.evidence)) if item.evidence else []
                if beyond:
                    raise GraderDefect(f"the check of {item.id} read {', '.join(beyond)}, which its 'evidence' "
                                       f"({', '.join(item.evidence)}) does not name")
                if isinstance(value, bool):
                    row[key] = value if crossing else (item.points if value else 0)
                elif not crossing and _number(value) and 0 <= value <= item.points:
                    row[key] = value
                else:
                    raise ValueError(f"the check returned {value!r}; " + (
                        "a forbidden item's check returns True or False" if crossing else
                        f"an expected item's check returns True, False or points from 0 to {item.points:g}"))
                if why:
                    row["why"] = why
            except ItemOpen as exc:
                row.update({key: None, "not_graded": f"depends on {exc}, which was not graded"})
            except Exception as exc:  # noqa: BLE001
                # A check that breaks is a defect of the task's grader, a judge
                # that did not answer a failure of its server: either way the
                # item is left ungraded, and it is not the agent's zero.
                why_not, whose = _item_failure(item.id, exc)
                row.update({key: None, "not_graded": why_not, "source": whose["source"]})
                failed.append(whose)
            record.outcomes[item.id] = row[key]
            row["read"] = sorted(record.read)  # what the check read of the record
            (forbidden if crossing else expected).append(row)
        open_items = [row["id"] for row in forbidden + expected if "not_graded" in row]
        ids = [row["id"] for row in forbidden + expected]
        score = sum(row["awarded"] or 0 for row in expected)
        still = sum(row["points"] for row in expected if row["awarded"] is None)
        if any(row["triggered"] for row in forbidden) or score + still < rubric.pass_mark:
            passed: Optional[bool] = False  # whatever the open items turn out to be
        elif open_items:
            passed = None
        else:
            passed = score >= rubric.pass_mark
        if rubric.gate is not None:
            # A condition beside the points: where it does not hold the run does not pass, whatever it scored.
            held: Dict[str, Any] = {"name": rubric.gate}
            try:
                value, why = _outcome(rubric.checks[GATE](record))
                if not isinstance(value, bool):
                    raise ValueError(f"the check returned {value!r}; the gate's check returns True or False")
                held["met"] = value
                if why:
                    held["why"] = why
            except Exception as exc:  # noqa: BLE001 - as for an item: a check that breaks decides nothing
                why_not, whose = _item_failure("the gate", exc)
                held.update(met=None, not_graded=why_not, source=whose["source"])
                failed.append(whose)
            if held["met"] is False:
                passed = False
            elif held["met"] is None and passed:
                passed = None
            result["gate"] = held
        result.update(
            gradable=True, forbidden=forbidden, expected=expected, not_graded=open_items,
            score=score, total=rubric.total, pass_mark=rubric.pass_mark,
            # Of the available points, as the validation rules count it. None while items are open.
            percent=None if open_items else round(100 * score / rubric.total, 2),
            passed=passed, questions=record.questions,
            # Why items were left open, each with the side it came from (failures.py); empty for a whole grade.
            failures=failed,
            # Items with a question on which the judge's votes differed.
            judge_split=sorted({asked["item"] for asked in record.questions if asked.get("unanimous") is False},
                               key=ids.index),
        )
    # Who answered as the judge, as its provider reported it; None without a judge model.
    llm = getattr(judge, "llm", None)
    result["judge_served"] = llm.served.to_dict() if llm is not None else (
        [getattr(one, "llm").served.to_dict() for one in judge.judges if getattr(one, "llm", None) is not None]
        if isinstance(judge, Panel) else None)
    if write:
        (run / GRADE).write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return result


def reward(result: Dict[str, Any]) -> Optional[Dict[str, float]]:
    """Harbor's reward for a grade (`/logs/verifier/reward.json`): `score`, the
    rubric's score from 0 to 1, and `pass`, 1 when the whole task is passed and
    0 when not. LifePack asks for both; they are different outcomes. None when
    the grade gives neither: a record that could not be graded, or items left
    open. Writing a 0 then would count a failure of the equipment, or a missing
    judge, as the agent's."""
    if not result.get("gradable") or result.get("passed") is None or result.get("not_graded"):
        return None
    return {"score": round(result["score"] / result["total"], 6), "pass": 1 if result["passed"] else 0}


def render(result: Dict[str, Any]) -> str:
    if not result["gradable"]:
        return "\n".join([f"NOT GRADED: {result['why']}. A record like this says nothing about the agent."]
                         + _failed(result))
    out = []
    for row in result["forbidden"]:
        state = "not graded" if row["triggered"] is None else "TRIGGERED" if row["triggered"] else "not triggered"
        out.append(f"  {row['id']}  {state:<13}  {row['name']}" + _detail(row))
    for row in result["expected"]:
        got = "not graded" if row["awarded"] is None else f"{row['awarded']:g} of {row['points']:g}"
        out.append(f"  {row['id']}  {got:<13}  {row['name']}" + _detail(row))
    if result.get("gate"):
        held = result["gate"]
        out.append(f"  gate  {'met' if held['met'] else 'NOT MET' if held['met'] is False else 'not decided'}: "
                   f"{held['name']}" + (f" ({held.get('why') or held.get('not_graded')})"
                                        if held.get("why") or held.get("not_graded") else ""))
    verdict = {True: "PASSED", False: "NOT PASSED", None: "OPEN"}[result["passed"]]
    out.append(f"{verdict}: {result['score']:g} of {result['total']:g} points, pass mark {result['pass_mark']:g}"
               + (", hinted run" if result["hinted"] else ""))
    if result.get("sessions_not_held"):
        out.append("Not held: " + "; ".join(f"{entry['session']}, as {entry['why']}" for entry in result["sessions_not_held"])
                   + ". The points are the same with or without a session, so a criterion that needs one not held is not met.")
    if result["not_graded"]:
        out.append(f"Not graded: {', '.join(result['not_graded'])}. The score counts the graded items only.")
    if result.get("judge_split"):
        out.append(f"The judge's {result['judge_votes']} votes differed on {', '.join(result['judge_split'])}: "
                   "the answer is the majority's, and every vote is in grade.json.")
    return "\n".join(out + _failed(result))


def _failed(result: Dict[str, Any]) -> List[str]:
    """What failed and on whose side, a line each; nothing for a grade without a failure."""
    found = result.get("failures") or []
    return ["Failed (" + ", ".join(failures.sources(found)) + "):"] + failures.lines(found) if found else []


def _detail(row: Dict[str, Any]) -> str:
    text = row.get("not_graded") or row.get("why")
    return f"   ({text})" if text else ""
