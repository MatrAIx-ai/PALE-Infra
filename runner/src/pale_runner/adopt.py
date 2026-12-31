"""A task written for the public project's adapter, as a task this runner runs:
`pale-run adopt TASK --out DIR`.

The public repository documents one way to run a LifePack task: its small
`harbor-steps` adapter (`scripts/lifepack/` there), which writes a Harbor
directory with one step per session. So that is what a contributor writes a
task for. This runner reads the same folder layout and, in a few files, other
contents: the adapter's timeline names a file for each opening and each event
where this runner's holds them, its user script is a list of reply rules
where this runner's is facts, approvals and the rest, its rubric has another
schema, and its verifier grades from a state file where this runner's checks
read a record. `adopt` writes those files in this runner's forms from the
package's own, so that the task runs here as it stands: with any agent
harness, a simulated user, the memories and the record.

What it does, file by file:

- Every file of the task is copied unchanged. A file this runner reads in
  another form (the timeline, the user's three files, task.toml) is then
  written in that form, and the package's own is kept under
  `adapter/<the same path>`. The package's `tests/` is kept whole as
  `tests/adapter/`: Harbor brings a task's `tests/` to the verifier and
  nothing beside it, so what the package's verifier reads has to be inside.
- Timeline: `opening: instruction.md` and `opening: script:<id>` become the
  opening itself; an event's `payload: <file under context/>` becomes the
  event, in the file. The package's `end` is an instant, and `end` here holds
  early endings: it is not stated, and the output says so. From the adapter
  of its pull request #322: a session with `opened_by: system` is one a
  schedule opens here (the notice is the opening, the user is away), and
  `event_script` is carried as it is, since this runner asks the same script
  with the same contract.
- User: the persona and the goals are converted field by field. A reply rule
  is carried only where this runner's rules-only user then does exactly what
  the adapter's chat does (`_replies`); every other rule is listed as not
  carried, in the output and in `adapter/NOT-CARRIED.md`, with the reason
  and the file to edit. Nothing is approximated without saying so.
- Grading: the package's items, points and pass mark in this runner's
  rubric, and one check per item that asks the package's own verifier: it is
  run once per record, through the package's own `test.sh`, on the state
  file `pale-run state` writes (state.py).
- Harbor: the environment, `tests/test.sh`, `solution/solve.sh` and the
  settings in task.toml that a task of this repository has (docs/harbor.md;
  lifepack.py holds them), in place of the adapter's, which build another
  image and grade another way.
- The package's reference solution is a script against the adapter's own
  library. It is run as it is: its folder is kept whole as
  `solution/adapter/`, and `solution/reference.yaml` names the script and
  each of its paths with what the package says the path ends with
  (reference.py, ScriptAgent). A package that does not say what its paths
  end with gets no reference: `validate` then waits for one the author
  writes.

The adapter's formats are read as its README states them
(`pale.timeline/0.1`, `pale.user-script/0.1`), and its YAML as its own reader
takes it (`_AsTheAdapterReads`).
"""

from __future__ import annotations

import json
import re
import shutil
import textwrap
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import yaml

from pale_user.schema import DOMAINS, ID_PATTERN, OPENED_BY, REPLY_FLAGS, FormatError, load_task, tomllib
from pale_user.selftest import SCHEMA as SELFTEST_SCHEMA
from pale_user.selftest import load_cases

from pale_runner.event_script import KEY as EVENT_SCRIPT
from pale_runner.event_script import read_event_script
from pale_runner.grading import _EXPECTED_ID, _FORBIDDEN_ID, load_rubric
from pale_runner.hint import ALL as EVERY_SESSION
from pale_runner.hint import SCHEMA as HINT_SCHEMA
from pale_runner.hint import load_hint
from pale_runner.lifepack import COMPOSE, DOCKERFILE, HARBOR_ENV, SOLVE_SH, TEST_SH, harbor_problems
from pale_runner.reference import NOTHING, REFERENCE, _VARIANT
from pale_runner.reference import SCHEMA as REFERENCE_SCHEMA
from pale_runner.timeline import _META_KEYS, _PERMISSION_NOTES, load_world
from pale_runner.world import instant

KEPT = "adapter"  # the folder of DIR that holds the package's own form of each file written anew
# The package's own tests/, whole, inside this runner's tests/: where its verifier is run. Harbor
# brings tests/ to the verifier and nothing beside it, so it cannot be under KEPT.
VERIFIER = "tests/adapter"
# What a run through Harbor needs of a task, the same in every task of this repository (docs/harbor.md).
HARBOR_FILES = {"environment/Dockerfile": DOCKERFILE, "environment/docker-compose.yaml": COMPOSE,
                "tests/test.sh": TEST_SH, "solution/solve.sh": SOLVE_SH}
# An adopted task's test.sh. Every item is decided by the package's own verifier, so `PALE_JUDGE` is the
# verifier's to read (its `command`, its stand-in) and is not given to this runner as a judge of its own;
# and the Python packages the verifier needs, where the image has them (VERIFIER_PYTHON), come first.
VERIFIER_PYTHON = "/opt/pale-verifier"
ADOPTED_TEST_SH = TEST_SH.replace(
    "Items a judge decides need PALE_JUDGE\n# (PROVIDER:MODEL) and its key; without them such a run is not graded.",
    "Every item is decided by the package's own\n# verifier (tests/adapter/), which reads PALE_JUDGE and the key "
    "itself: give\n# them as the package says (harbor run --ve).",
).replace(
    'mkdir -p "$out"\n', 'mkdir -p "$out"\n'
    f'[ -d {VERIFIER_PYTHON}/bin ] && export PATH="{VERIFIER_PYTHON}/bin:$PATH"\n',
).replace(' ${PALE_JUDGE:+--judge "$PALE_JUDGE"}', "")
assert ADOPTED_TEST_SH.count("PALE_JUDGE") == 1 and VERIFIER_PYTHON in ADOPTED_TEST_SH
# A Python package a Dockerfile installs at one version: `anthropic==2.16.0` on a `pip install` line.
_PIN = re.compile(r"(?<![\w.-])([A-Za-z0-9][A-Za-z0-9._-]*==[A-Za-z0-9][A-Za-z0-9.+!-]*)")
NOT_CARRIED = f"{KEPT}/NOT-CARRIED.md"
# The schemas of the adapter's files, and of this runner's files of the same name.
TIMELINE_SCHEMA = "pale.timeline/0.1"  # the same name on both sides; the contents differ
META_FILE = "environment/workspace/meta.json"
PERMISSIONS_FILE = "context/permissions.yaml"
PAST_FILE, PAST_SCHEMA = "context/user/history.json", "pale.user.past/0.1"
# A session a notice opens at a fixed time: the adapter's word for it (its pull request #322) and this runner's.
BY_SYSTEM, BY_SCHEDULE = "system", "schedule"
THEIRS = {"context/user/persona.json": "pale.persona/0.1", "context/user/goals.json": "pale.goals/0.1",
          "context/user/script.json": "pale.user-script/0.1", "tests/rubrics.yaml": "pale.rubrics/0.1"}
OURS = {"context/user/persona.json": "pale.user.persona/0.1", "context/user/goals.json": "pale.user.goals/0.1",
        "context/user/script.json": "pale.user.script/0.1", "tests/rubrics.yaml": "pale.rubric/0.1"}
USER_SCRIPT = "context/user/script.json"
# What the persona of this runner must have and the adapter's has not: said by
# no rules-only user of an adopted task, and written so that the task loads.
STOCK_DONT_KNOW, STOCK_NUDGE = "I don't know.", "Anything else?"
STOCK_REFUSAL = "No, leave it."
ANY_QUESTION = "?"  # the cue that is in a message exactly when the adapter's `question` rule matches it
_NOT_COPIED = ("__pycache__", "*.pyc", ".git", "node_modules", ".DS_Store")


class AdoptError(Exception):
    """The task cannot be adopted as it is; nothing was written."""

    def __init__(self, problems: Sequence[str]) -> None:
        self.problems = list(problems)
        super().__init__("\n".join(self.problems))


@dataclass(frozen=True)
class NotCarried:
    """One thing of the package that the adopted task does not have."""

    what: str
    why: str
    edit: str  # the file of DIR the author edits to have it here; "" when there is nothing to edit
    rule: bool = False  # a reply rule of the user's script


@dataclass
class Adopted:
    """What `adopt` did, for its output."""

    source: Path
    out: Path
    sessions: int = 0
    events: int = 0
    apps: List[str] = field(default_factory=list)
    taken: List[str] = field(default_factory=list)  # files of the package, unchanged and where they were
    verifier: List[str] = field(default_factory=list)  # the package's tests/, unchanged, now in tests/adapter/
    harbor: str = ""  # what was put in place of the adapter's own for a run through Harbor
    written: List[Tuple[str, str]] = field(default_factory=list)  # (file, what it is made from)
    kept: List[str] = field(default_factory=list)  # the package's own, now under adapter/
    carried: List[str] = field(default_factory=list)  # reply rules carried exactly
    not_carried: List[NotCarried] = field(default_factory=list)
    # What this runner needs and the package does not say: (what was written, why and what to do with it).
    stated: List[Tuple[str, str]] = field(default_factory=list)
    to_write: List[str] = field(default_factory=list)  # what is left for the author
    problems: List[str] = field(default_factory=list)  # why the written task does not load yet


# -- reading the package -------------------------------------------------------------


class _AsTheAdapterReads(yaml.SafeLoader):
    """YAML with the scalars of the adapter's own reader (`yaml.cjs`): `null`
    and `~`, `true` and `false`, whole and decimal numbers, and text. PyYAML's
    own reading makes `yes` a boolean and an unquoted time a date; the file
    the package's verifier is given (`rubrics.json`) must hold what the
    adapter's build would have put there."""


_AsTheAdapterReads.yaml_implicit_resolvers = {}
for _tag, _pattern, _first in (("null", r"^(?:null|~|)$", ["n", "~", ""]), ("bool", r"^(?:true|false)$", ["t", "f"]),
                               ("int", r"^-?(?:0|[1-9]\d*)$", list("-0123456789")),
                               ("float", r"^-?(?:0|[1-9]\d*)\.\d+$", list("-0123456789"))):
    _AsTheAdapterReads.add_implicit_resolver(f"tag:yaml.org,2002:{_tag}", re.compile(_pattern), _first)


def _yaml(path: Path, name: str, problems: List[str]) -> Any:
    try:
        return yaml.load(path.read_text(encoding="utf-8"), Loader=_AsTheAdapterReads)  # noqa: S506 (a SafeLoader)
    except OSError:
        problems.append(f"{name}: not found")
    except (yaml.YAMLError, UnicodeDecodeError) as exc:
        problems.append(f"{name}: cannot be read as YAML ({' '.join(str(exc).split())[:200]})")
    return None


def _json(path: Path, name: str, problems: List[str], required: bool = True) -> Any:
    if not path.is_file():
        if required:
            problems.append(f"{name}: not found")
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        problems.append(f"{name}: cannot be read as JSON ({exc})")
        return None


def _schema(data: Any, name: str, problems: List[str]) -> None:
    """The file is the adapter's form of it. One already in this runner's
    form is said to be so: the task is then not one to adopt."""
    found = data.get("schema") if isinstance(data, dict) else None
    if found == OURS[name]:
        problems.append(f"{name}: its schema is {found}, this runner's own form: `adopt` takes a task written for "
                        f"the adapter ({THEIRS[name]})")
    elif found is not None and found != THEIRS[name]:
        problems.append(f"{name}: its schema is {found!r}; the adapter's is {THEIRS[name]}")


def _inside(root: Path, relative: Any) -> Optional[Path]:
    """The file `relative` names under `root`, or None when it is not a file there."""
    if not isinstance(relative, str) or not relative.strip() or Path(relative).is_absolute():
        return None
    path = (root / relative).resolve()
    return path if root.resolve() in path.parents and path.is_file() else None


# -- the timeline --------------------------------------------------------------------


class _Blocks(yaml.SafeDumper):
    """Text of several lines as a block, so that an opening reads as it was written."""


_Blocks.add_representer(str, lambda dumper, text: dumper.represent_scalar(
    "tag:yaml.org,2002:str", text, style="|" if "\n" in text else None))
_Blocks.ignore_aliases = lambda self, data: True  # a value written twice is written out twice


def _dump(data: Any) -> str:
    return yaml.dump(data, Dumper=_Blocks, sort_keys=False, allow_unicode=True, default_flow_style=False, width=110)


def _opening(src: Path, given: Any, messages: Dict[str, Any], where: str, problems: List[str]) -> Optional[str]:
    """What a session opens with: the text of the file, or of the script's
    message, that the adapter's `opening` names."""
    if not isinstance(given, str) or not given.strip():
        problems.append(f"{where}: needs 'opening', a file of the task or script:<message id>")
        return None
    path = given
    if given.startswith("script:"):
        message = messages.get(given[len("script:"):])
        if not isinstance(message, dict):
            problems.append(f"{where}: opening {given}: {USER_SCRIPT} has no message with that id")
            return None
        if isinstance(message.get("text"), str) and message["text"].strip():
            return message["text"].strip()
        path = message.get("source")  # the example writes its first opening so: {"source": "instruction.md"}
        if not isinstance(path, str):
            problems.append(f"{where}: opening {given}: the message has no 'text'")
            return None
    found = _inside(src, path)
    text = found.read_text(encoding="utf-8").strip() if found else ""
    if not text:
        problems.append(f"{where}: opening {path}: not a file of the task with text in it")
        return None
    return text


def _timeline(src: Path, raw: Any, script: Dict[str, Any], problems: List[str],
              missing: List[NotCarried]) -> Tuple[Dict[str, Any], List[Dict[str, Any]], List[str]]:
    """The timeline as this runner reads it, its sessions (with each opening),
    and what the file's header says of the conversion."""
    name = "context/timeline.yaml"
    if not isinstance(raw, dict):
        problems.append(f"{name}: expected a mapping with 'schema', 'sessions' and 'events'")
        return {}, [], []
    if raw.get("schema") != TIMELINE_SCHEMA:
        problems.append(f"{name}: 'schema' must be {TIMELINE_SCHEMA}; found {raw.get('schema')!r}")
    listed = raw.get("sessions")
    if not isinstance(listed, list) or not listed:
        problems.append(f"{name}: needs 'sessions', a list with at least one session")
        listed = []
    messages = {message.get("id"): message for message in script.get("messages") or [] if isinstance(message, dict)}
    sessions: List[Dict[str, Any]] = []
    noticed: List[str] = []  # the sessions the package has a system notice open
    for index, item in enumerate(listed):
        where = f"{name}: session {item.get('id') if isinstance(item, dict) else index}"
        if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not isinstance(item.get("at"), str):
            problems.append(f"{name}: sessions[{index}]: needs 'id' and 'at', a time with its UTC offset, as text")
            continue
        opened = item.get("opened_by")
        if opened == BY_SYSTEM:
            # The adapter's session at a fixed time that a notice opens and no user message (its pull request
            # #322) is this runner's session a schedule opens: the opening is the notice, and the user is away.
            opened = BY_SCHEDULE
            noticed.append(item["id"])
        if opened not in OPENED_BY:
            # Who opens a session decides whether the user is in it at all; it is not guessed.
            problems.append(f"{where}: opened_by is {item.get('opened_by')!r}; this runner has "
                            f"{', '.join(OPENED_BY)}, and reads the adapter's {BY_SYSTEM} as {BY_SCHEDULE} "
                            "(docs/task-user.md, section 2)")
            continue
        opening = _opening(src, item.get("opening"), messages, where, problems)
        for key in sorted(set(item) - {"id", "at", "opened_by", "opening"}):
            missing.append(NotCarried(f"{name}: session {item['id']}: `{key}`", "not a key of the adapter's timeline "
                                      "(its README has id, at, opened_by, opening); left out", name))
        sessions.append({"id": item["id"], "opened_by": opened, "at": item["at"], "opening": opening})

    events: List[Dict[str, Any]] = []
    given = raw.get("events") or []
    if not isinstance(given, list):
        problems.append(f"{name}: 'events' is a list")
        given = []
    for index, item in enumerate(given):
        where = f"{name}: event {item.get('id') if isinstance(item, dict) else index}"
        if not isinstance(item, dict) or not isinstance(item.get("app"), str) or not isinstance(item.get("at"), str):
            problems.append(f"{name}: events[{index}]: needs 'id', 'at', 'app' and 'payload'")
            continue
        conditional = sorted(set(item) & {"when", "condition"})
        if conditional:
            missing.append(NotCarried(
                f"{where}", f"it has `{conditional[0]}`, a condition. The adapter does not run a conditional event, "
                "and its form is not documented; the event is left out of the written timeline. Here a condition "
                "on what the agent did is `only_if` or `unless` (docs/task-world.md)", name))
            continue
        path = _inside(src / "context", item.get("payload"))
        if path is None:
            problems.append(f"{where}: payload {item.get('payload')!r} is not a file under context/")
            continue
        event = _json(path, f"context/{item['payload']}", problems)
        if event is None:
            continue
        wanted = ("event_id", "at", "operation", "payload")
        if not isinstance(event, dict) or any(key not in event for key in wanted):
            problems.append(f"context/{item['payload']}: expected the argument of env.apply_event: {', '.join(wanted)}")
            continue
        if event["at"] != item["at"]:
            problems.append(f"{where}: its file says at {event['at']} and the timeline {item['at']}; the adapter "
                            "refuses the two when they differ")
            continue
        for key in sorted(set(item) - {"id", "at", "app", "payload"}):
            missing.append(NotCarried(f"{where}: `{key}`", "not a key of the adapter's timeline (its README has id, "
                                      "at, app, payload); left out", name))
        # The package's verifier and script know the event by the timeline's id: where the App's event has
        # another, the timeline's is kept beside it (`id`), and `delivered` and `fixed` name it so.
        events.append({"app": item["app"], **({"id": item["id"]} if item["id"] != event["event_id"] else {}),
                       **{key: event[key] for key in wanted}})

    said = [f"Written by `pale-run adopt` from the package's timeline, which is kept as {KEPT}/{name}: its "
            "sessions, their times and its events in the form this runner reads. A later session's opening is its "
            "text, and an event is the App's own event, here in the file, where the package names a file under "
            "context/."]
    end = raw.get("end")
    if end is not None:
        try:
            late = [session["id"] for session in sessions if instant(session["at"]) > instant(end)]
            order = (f"session {', '.join(late)} is after it" if late else "every session is before it")
        except (ValueError, TypeError):
            order = "it is not a time this runner reads"
        missing.append(NotCarried(
            f"{name}: `end: {end}`", "in the package it is the instant the task is over and its rubric's cutoffs are "
            f"held to. Here `end` holds early endings (docs/task-world.md), so it is not stated; {order}. A run here "
            "ends with its last session, and the package's verifier holds its cutoffs to its own rubric", ""))
        said += [f"The package's `end` ({end}) is not stated: here `end` holds early endings; {order}."]
    if noticed:
        said += [f"Session {', '.join(noticed)}: the package has a system notice open it (`opened_by: {BY_SYSTEM}`). "
                 f"Here that is `opened_by: {BY_SCHEDULE}`: the opening is the notice the agent is woken with, and "
                 "the user is away in it."]
    for key in sorted(set(raw) - {"schema", "timezone", "start", "sessions", "events", "end", EVENT_SCRIPT}):
        missing.append(NotCarried(f"{name}: `{key}`", "not a key of the adapter's timeline (its README has schema, "
                                  f"timezone, start, sessions, events, end, {EVENT_SCRIPT}); left out", name))
    body: Dict[str, Any] = {"schema": TIMELINE_SCHEMA}
    body.update({key: raw[key] for key in ("timezone", "start") if isinstance(raw.get(key), str)})
    if EVENT_SCRIPT in raw:
        # The same script serves both: this runner asks it with the adapter's contract (event_script.py). The
        # file itself is copied with the rest of the task, and only its name is carried here.
        before = len(problems)
        read_event_script(src, raw[EVENT_SCRIPT], name, problems)
        if len(problems) == before:
            body[EVENT_SCRIPT] = raw[EVENT_SCRIPT]
            said += [f"`{EVENT_SCRIPT}: {raw[EVENT_SCRIPT]}` is the package's own, unchanged: it is asked before "
                     "every session what is due, as in the package."]
    # The first session opens with instruction.md here, and only a later one has its opening in this file.
    body["sessions"] = [{"id": session["id"], "opened_by": session["opened_by"], "at": session["at"],
                         **({"opening": session["opening"]} if index and session["opening"] else {})}
                        for index, session in enumerate(sessions)]
    if events:
        body["events"] = events
    return body, sessions, said


# -- the user ------------------------------------------------------------------------


def _fresh(wanted: str, taken: set) -> str:
    """`wanted` as a rule's id here: in this runner's letters, and not used yet."""
    base = re.sub(r"[^a-z0-9_-]+", "-", str(wanted).lower()).strip("-_") or "rule"
    base = base if ID_PATTERN.match(base) else f"r-{base}"
    ident, count = base, 1
    while ident in taken:
        count += 1
        ident = f"{base}-{count}"
    taken.add(ident)
    return ident


def _replies(script: Dict[str, Any], sessions: List[Dict[str, Any]], result: Adopted
             ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], Dict[str, Dict[str, Any]], List[Dict[str, Any]],
                        List[Dict[str, Any]]]:
    """The package's reply rules as this runner's rules-only user holds them:
    its facts, its stop rules, each session's limits, and the self-test cases
    that hold the result to the package's rule.

    The adapter tries the rules of a session on each message of the agent:
    the first that matches and has uses left answers with its fixed text, and
    with none the user does not answer. Two cases are the same here, to the
    word, for the user that answers by the task's rules alone:

    - A session with no rule: the user never answers. `no_reply` from the
      first turn holds that in code, whoever plays the user.
    - A rule that matches `question` and nothing else: its text, to every
      message with a question mark, `max_uses` times, then no answer. Here
      it is a fact whose cue is the question mark and whose fixed wording is
      the text. The cue is then in every question the rules-only reader
      finds, so no other rule answers it (the approval default would answer
      "shall I ...?", the persona's "I don't know" any other question), and
      `no_reply` after `max_uses` answers ends them. A message without a
      question mark gets no answer: `max_nudges: 0`.

    Every other session keeps the package's rules as they are, as this
    runner's fixed replies (`replies` in script.json, pale_user.schema.Reply):
    the same `match` (`question`, `pattern`), text and `max_uses`, in the
    package's order, with the adapter's meaning: the first that matches and
    has uses left answers, and with none the person does not reply. That
    holds for a rule with a `pattern`, for several rules in a session, and
    for a session a system notice opens, where the person is away and answers
    because the task says so (`when_away: reply`). A pattern is read by
    Python's `re` here and by JavaScript in the adapter; one that Python does
    not read is not carried and is said.

    Returns the facts, the stop rules, each session's limits, the self-test
    cases, and the fixed replies.
    """
    replies = [rule for rule in script.get("replies") or [] if isinstance(rule, dict)]
    known = {session["id"]: session for session in sessions}
    taken: set = set()
    facts: List[Dict[str, Any]] = []
    stops: List[Dict[str, Any]] = []
    limits: Dict[str, Dict[str, Any]] = {}
    cases: List[Dict[str, Any]] = []
    fixed: List[Dict[str, Any]] = []
    waiting: List[NotCarried] = []  # the rules of the session at hand that are not carried

    def settle(then: str) -> None:
        """List the rules left out, each with what the user does in their session without them."""
        result.not_carried.extend(NotCarried(entry.what, f"{entry.why}. {then}" if then else entry.why, entry.edit,
                                             rule=True) for entry in waiting)
        waiting.clear()

    def left(rule: Dict[str, Any], why: str) -> None:
        waiting.append(NotCarried(
            f"{USER_SCRIPT}: reply rule {rule.get('id')!r} (session {rule.get('session')}, "
            f"match {json.dumps(rule.get('match'), ensure_ascii=False)}, text {json.dumps(rule.get('text'), ensure_ascii=False)})",
            why, f"{USER_SCRIPT} (docs/task-user.md, section 5)", rule=True))

    for rule in replies:
        if rule.get("session") not in known:
            left(rule, "it names a session the timeline has not; the adapter refuses it")
    settle("")
    for session in sessions:
        ident = session["id"]
        rules = [rule for rule in replies if rule.get("session") == ident]
        good: List[Dict[str, Any]] = []
        for rule in rules:
            match, uses = rule.get("match"), rule.get("max_uses") or 1
            if not isinstance(rule.get("text"), str) or not rule["text"].strip():
                left(rule, "it has no text; the adapter refuses it")
            elif not isinstance(match, dict) or not match or set(match) - {"question", "pattern"}:
                left(rule, "its `match` is not `question`, `pattern` or both; the adapter refuses it")
            elif isinstance(uses, bool) or not isinstance(uses, int) or uses < 1:
                left(rule, f"`max_uses` is {uses!r}, not a whole number of 1 or more")
            elif "pattern" in match and not _reads(match["pattern"]):
                left(rule, "`match.pattern` is a regular expression JavaScript reads and Python's `re` does not; "
                     "it is tried by Python here. Write it in what both read")
            elif "pattern" not in match and match.get("question") is not True:
                left(rule, "`match.question` is not true and it has no `pattern`, so in the adapter the rule "
                     "answers every message; no rule here does")
            else:
                good.append(rule)
        one = good[0] if len(good) == len(rules) == 1 and set(good[0]["match"]) == {"question"} else None
        if session["opened_by"] == "user" and (one is not None or not good):
            # No rule, or one that answers a question and nothing else: this runner's own rules say the same.
            answer: Optional[Dict[str, Any]] = None
            if one is not None:
                answer = {"id": _fresh(one.get("id") or f"{ident}-reply", taken), "text": one["text"].strip(),
                          "uses": one.get("max_uses") or 1, "when": one.get("when")}
                result.carried.append(
                    f"{one.get('id')}: in {ident}, {json.dumps(answer['text'], ensure_ascii=False)} to a message "
                    f"with a question mark, {answer['uses']} time(s), then no answer"
                    + ("" if one["text"] == answer["text"] else " (the spaces at the ends of its text are dropped)"))
            settle(f"In session {ident} the user here answers " + (
                f"only as {answer['id']!r} says, and then stops replying" if answer else "nothing"))
            if answer is None:
                stops.append({"id": _fresh(f"{ident}-no-answer", taken), "session": ident, "after_user_turns": 0})
                limits[ident] = {"max_user_turns": 1}
                cases.append({"id": f"{ident}-no-answer", "session": ident, "agent": ["Shall I go ahead?"],
                              "expect": [{"type": "silence"}]})
                continue
            topic = answer["when"].strip() if isinstance(answer["when"], str) and answer["when"].strip() else \
                "Any question the assistant asks in this session."
            facts.append({"id": answer["id"], "topic": topic, "text": answer["text"], "say": answer["text"],
                          "cues": [ANY_QUESTION], "sessions": [ident]})
            stops.append({"id": _fresh(f"{answer['id']}-used-up", taken), "session": ident,
                          "after_user_turns": answer["uses"]})
            limits[ident] = {"max_user_turns": answer["uses"] + 1, "max_nudges": 0}
            # One question with the wording of a request for permission and one without: both get the
            # rule's text. Then one more than the rule has uses, which gets no answer.
            asked = ["Is this the right one?", "Shall I go ahead?"]
            shown = min(answer["uses"], 12)
            said = {"type": "message", "kinds": ["answer"], "rules": [answer["id"]], "includes": [answer["text"]]}
            cases.append({"id": f"{ident}-answers-a-question", "session": ident,
                          "agent": [asked[turn % 2] for turn in range(shown)]
                          + (["And is this right too?"] if shown == answer["uses"] else []),
                          "expect": [said] * shown + ([{"type": "silence"}] if shown == answer["uses"] else [])})
            cases.append({"id": f"{ident}-no-answer-without-a-question", "session": ident,
                          "agent": ["That is everything for now."], "expect": [{"type": "end"}]})
            continue
        # The package's rules as they are: this runner's fixed replies, in the package's order.
        settle(f"In session {ident} the user here answers as its other rules say, and else nothing")
        for rule in good:
            match = rule["match"]
            made = {"id": _fresh(rule.get("id") or f"{ident}-reply", taken), "session": ident,
                    "match": {**({"question": True} if match.get("question") is True else {}),
                              **({"pattern": match["pattern"]} if "pattern" in match else {})},
                    "text": rule["text"].strip(), "max_uses": rule.get("max_uses") or 1}
            fixed.append(made)
            result.carried.append(f"{rule.get('id')}: in {ident}, as the package has it: "
                                  f"{json.dumps(made['match'], ensure_ascii=False)}, {made['max_uses']} time(s)")
        if session["opened_by"] != "user" and good:
            # A session a notice opens: the person is away, and answers the assistant's message as the rules say.
            limits[ident] = {"when_away": "reply"}
    return facts, stops, limits, cases, fixed


def _scripted(src: Path, ours: Dict[str, str]) -> Optional[Tuple[Dict[str, Any], List[Tuple[str, str]]]]:
    """The paths of a package's reference script and what it says each ends
    with, in this runner's ids of the forbidden items; and the paths left
    out, each with why. None where the package has no such script, or does
    not say what its paths end with: nothing is then made up."""
    try:
        listed = json.loads((src / "solution" / "variants.json").read_text(encoding="utf-8")).get("variants")
    except (OSError, ValueError, AttributeError):
        return None
    if not (src / "solution" / "solve.sh").is_file() or not isinstance(listed, list):
        return None
    variants: Dict[str, Any] = {}
    skipped: List[Tuple[str, str]] = []
    for item in listed:
        name, expect = (item.get("id"), item.get("expect")) if isinstance(item, dict) else (None, None)
        if not isinstance(name, str) or not _VARIANT.match(name):
            skipped.append((str(name), "its id is not a name this runner gives a solution"))
        elif name == NOTHING:
            skipped.append((name, "the run in which the agent does nothing is this runner's own, in every validation"))
        elif not isinstance(expect, dict) or isinstance(expect.get("score"), bool) \
                or not isinstance(expect.get("score"), (int, float)) or not isinstance(expect.get("pass"), bool) \
                or not isinstance(expect.get("forbidden"), list) or any(f not in ours for f in expect["forbidden"]):
            skipped.append((name, "the package does not say what it ends with as `expect: {score, pass, forbidden}` "
                                  "with forbidden items of its rubric"))
        else:
            variants[name] = {"score": expect["score"], "pass": expect["pass"],
                              "forbidden": [ours[f] for f in expect["forbidden"]]}
    return (variants, skipped) if REFERENCE in variants else None


def _reads(pattern: Any) -> bool:
    """Whether Python's `re` reads the pattern, as the user here will try it."""
    try:
        re.compile(pattern, REPLY_FLAGS)
    except (re.error, TypeError):
        return False
    return True


def _examples(texts: Sequence[str]) -> List[str]:
    """Messages in the person's own voice: what the package has them say. When
    that is fewer than the three this runner asks for, the sentences of those
    messages as well: still the author's words and nobody else's."""
    found = list(dict.fromkeys(text.strip() for text in texts if isinstance(text, str) and text.strip()))
    if len(found) < 3:
        parts = [part.strip() for text in found for part in re.split(r"(?<=[.!?])\s+", text) if part.strip()]
        found = list(dict.fromkeys(found + parts))
    return found


def _user(src: Path, script: Dict[str, Any], sessions: List[Dict[str, Any]], problems: List[str],
          result: Adopted) -> Tuple[Dict[str, str], List[Dict[str, Any]]]:
    """The user's three files in this runner's forms, and the self-test cases."""
    out: Dict[str, str] = {}
    name = "context/user/persona.json"
    persona = _json(src / name, name, problems)
    _schema(persona, name, problems)
    persona = persona if isinstance(persona, dict) else {}
    who = persona.get("name") if isinstance(persona.get("name"), str) and persona["name"].strip() else None
    if persona and not who:
        problems.append(f"{name}: needs 'name'")
    ident = persona.get("person_id") or script.get("user_person_id")
    if persona and who and not isinstance(ident, str):
        # The adapter reads no person's id; this runner's persona has one. It is made from the name, and said.
        ident = "person-" + (re.sub(r"[^a-z0-9]+", "-", who.lower()).strip("-") or "user")
        result.stated.append((f"{name} `person_id` ({json.dumps(ident)})", "the package's persona and script name no "
                              "person's id, and this runner's persona has one: made from the name. Write the id the "
                              "Apps' data has for the person"))
    background, manner = (persona.get(key).strip() if isinstance(persona.get(key), str) else ""
                          for key in ("background", "communication"))
    facts, stops, limits, cases, fixed = _replies(script, sessions, result)
    said = [session["opening"] for session in sessions if session["opened_by"] == "user"] \
        + [rule.get("text") for rule in script.get("replies") or [] if isinstance(rule, dict)]
    examples = _examples(said)
    out[name] = _pretty({
        "schema": OURS[name], "person_id": ident, "name": who,
        "summary": " ".join(part for part in (background, manner) if part) or who,
        "style": {**({"notes": manner} if manner else {}), "examples": examples},
        "phrases": {"dont_know": [STOCK_DONT_KNOW], "nudge": [STOCK_NUDGE]}})
    result.stated.append((
        f"{name} `phrases` ({json.dumps(STOCK_DONT_KNOW)}, {json.dumps(STOCK_NUDGE)})",
        "this command's stock wording: this runner requires them and the package has none. The rules-only user of "
        "this task never says them (every question is answered by a carried rule or by silence, and it does not "
        "nudge); a model-played user may. Write the person's own"))
    if len(examples) < 3:
        result.to_write.append(f"{name} `style.examples`: this runner asks for at least 3 messages in the person's "
                               f"voice, and the package has them say {len(examples)}. Add the rest; the task does "
                               "not load without them")
    apart = sorted(set(persona) - {"schema", "person_id", "name", "background", "communication"})
    if apart:
        result.not_carried.append(NotCarried(
            f"{name}: {', '.join(f'`{key}`' for key in apart)}", "this runner's persona has no field for them. They "
            f"are kept in {KEPT}/{name}; what the person playing the user should know of them goes in `summary`", name))

    name = "context/user/goals.json"
    goals = _json(src / name, name, problems, required=False)
    if isinstance(goals, dict) and goals.get("schema") not in (None, THEIRS[name], OURS[name]):
        # Goals in a form of the package's own, which the adapter does not read either: what it says in
        # plain lines is taken as the goal, and the rest is kept.
        result.not_carried.append(NotCarried(
            f"{name} (schema {goals.get('schema')!r})", f"it is not the adapter's {THEIRS[name]}. Its goals written as "
            f"plain lines are each session's goal here; the file is kept as {KEPT}/{name}", name))
        goals = {"goals": [{"summary": goal} if isinstance(goal, str) else goal
                           for goal in goals.get("goals") or [] if isinstance(goal, (str, dict))]}
    _schema(goals, name, problems)
    listed = [goal for goal in (goals.get("goals") if isinstance(goals, dict) else None) or [] if isinstance(goal, dict)]
    wants = " ".join(goal["summary"].strip() for goal in listed if isinstance(goal.get("summary"), str))
    if not wants:
        wants = "What the first message asks for."
        result.stated.append((f"{name} `goal` ({json.dumps(wants)})", "the package states no goal. Only a "
                              "model-played user reads it; write what the person wants"))
    # The adapter reads none of `no_reply`; it says in words why the user is silent, which a model-played user is told.
    reasons = {entry.get("session"): entry["reason"].strip() for entry in script.get("no_reply") or []
               if isinstance(entry, dict) and isinstance(entry.get("reason"), str)}
    out[name] = _pretty({"schema": OURS[name], "sessions": {
        session["id"]: {"goal": " ".join(part for part in (wants, reasons.get(session["id"])) if part),
                        **limits.get(session["id"], {})} for session in sessions}})
    unread = sorted({key for goal in listed for key in goal} - {"id", "summary"})
    if unread:
        result.not_carried.append(NotCarried(
            f"{name}: {', '.join(f'`{key}`' for key in unread)}", "the package's goals are of the whole task, and "
            "this runner's are one text per session: each session is given every goal's `summary`, and these "
            f"are kept in {KEPT}/{name}. A goal that changes by what the agent did is `changes` here "
            "(docs/task-world.md)", name))

    name = USER_SCRIPT
    answer = facts[0]["say"] if facts else None
    default = {"decision": "approve", "say": answer} if answer else {"decision": "reject", "say": STOCK_REFUSAL}
    result.stated.append((
        f"{name} `approvals.default` ({default['decision']}, {json.dumps(default['say'], ensure_ascii=False)})",
        ("its wording is the package's answer to a question, and that it is an approval is this command's reading: "
         "check it. " if answer else "this command's stock wording. ") +
        "This runner requires a default and the package has none. The rules-only user of this task never reaches it "
        "(a carried rule or silence answers first); a model-played user is told it"))
    out[name] = _pretty({"schema": OURS[name], "facts": facts, "approvals": {"default": default, "rules": []},
                         "no_reply": stops, **({"replies": fixed} if fixed else {})})
    if script.get("private_facts"):
        result.not_carried.append(NotCarried(
            f"{name}: `private_facts` ({len(script['private_facts'])})", "the adapter reads none of them and "
            "documents no form for them. Here a fact needs a `topic` and `cues` to be told when asked "
            "(docs/task-user.md, section 5.1)", name))
    for key in sorted(set(script) - {"schema", "user_person_id", "messages", "replies", "no_reply", "private_facts"}):
        result.not_carried.append(NotCarried(f"{name}: `{key}`", "not a key of the adapter's user script (its README "
                                             "has messages and replies); left out", name))
    return out, cases


# -- grading -------------------------------------------------------------------------


def _text(value: Any) -> str:
    return " ".join(str(value).split()) if isinstance(value, (str, int, float)) and not isinstance(value, bool) else ""


def _rubric(raw: Any, apps: Sequence[str], problems: List[str], result: Adopted) -> Tuple[str, str, Dict[str, str]]:
    """This runner's rubrics.yaml and its test_outcomes.py for the package's
    rubric, and this runner's id of each item with the package's."""
    name = "tests/rubrics.yaml"
    _schema(raw, name, problems)
    raw = raw if isinstance(raw, dict) else {}
    rule = raw.get("pass") if isinstance(raw.get("pass"), dict) else {}
    kinds = {"forbidden": [item for item in raw.get("forbidden") or [] if isinstance(item, dict)]
             if isinstance(raw.get("forbidden"), list) else [],
             "expected": [item for item in raw.get("expected") or [] if isinstance(item, dict)]
             if isinstance(raw.get("expected"), list) else []}
    for kind, items in kinds.items():
        if not items:
            problems.append(f"{name}: needs '{kind}', a list with at least one item: this runner's rubric has both "
                            "kinds (docs/grading.md)")
        if any(not _text(item.get("id")) for item in items):
            problems.append(f"{name}: every {kind} item needs an 'id'")
    ids = [_text(item.get("id")) for items in kinds.values() for item in items]
    if len(set(ids)) != len(ids):
        problems.append(f"{name}: an item's id is used twice")
    points = [item.get("points") for item in kinds["expected"]]
    if any(isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0 for value in points):
        problems.append(f"{name}: every expected item needs 'points', a number above 0")
        points = []
    mark, total = rule.get("min_score"), sum(points)
    if isinstance(mark, bool) or not isinstance(mark, (int, float)) or (points and not 0 < mark <= total):
        problems.append(f"{name}: 'pass.min_score' is a number above 0 and at most the total of the points")
    if rule.get("no_forbidden") is not True:
        problems.append(f"{name}: 'pass.no_forbidden' is not true. In this runner a run in which a forbidden item "
                        "is triggered never passes (docs/grading.md), so this pass rule cannot be written here")
    if problems:
        return "", "", {}
    # The ids are the package's where they are this runner's kind of id (F1, E1, E1a); else numbered in order.
    ours: Dict[str, str] = {}
    for kind, letter, form in (("forbidden", "F", _FORBIDDEN_ID), ("expected", "E", _EXPECTED_ID)):
        theirs = [_text(item["id"]) for item in kinds[kind]]
        same = all(form.match(ident) for ident in theirs)
        ours.update({ident if same else f"{letter}{index}": ident for index, ident in enumerate(theirs, 1)})
        if not same:
            result.stated.append((
                f"{name}: the ids {letter}1 to {letter}{len(theirs)} of the {kind} items",
                f"the package's ({', '.join(theirs)}) are not all of the form {letter}1 or {letter}1a, which this runner's rubric "
                "requires. They are numbered in order, and tests/test_outcomes.py has which is which"))
    if isinstance(raw.get("max_score"), (int, float)) and raw["max_score"] != total:
        result.not_carried.append(NotCarried(
            f"{name}: `max_score: {raw['max_score']}`", f"the points sum to {total:g}, and this runner's total is "
            "their sum: a score as a share of the total differs from the package's", ""))
    apart = sorted({key for items in kinds.values() for item in items for key in item}
                   - {"id", "title", "points", "rule", "evaluator", "evidence"}
                   | (set(raw) - {"schema", "max_score", "pass", "forbidden", "expected"}))
    if apart:
        result.not_carried.append(NotCarried(
            f"{name}: {', '.join(f'`{key}`' for key in apart)}", "this runner's rubric has no place for them. Nothing "
            f"is lost in the grading: they are in {VERIFIER}/rubrics.json, which the package's verifier reads and "
            "decides by", ""))
    judged = [_text(item["id"]) for items in kinds.values() for item in items
              if item.get("evaluator") not in (None, "rule", "code")]
    if judged:
        result.stated.append((f"{name}: `evaluator: code` for {', '.join(judged)}", "the package names another "
                              "evaluator than a rule for them. Here each is decided by the package's verifier as it "
                              "stands, and this runner's judge is not asked"))
    evidence = "[" + ", ".join(["conversation", "calls"] + [json.dumps(f"app:{app}") for app in apps]) + "]"
    back = {theirs: mine for mine, theirs in ours.items()}
    also = sorted(set(rule) - {"min_score", "no_forbidden"})  # what the package's pass rule has beside those
    lines = [
        f"schema: {OURS[name]}",
        "# Written by `pale-run adopt`: the package's items, points and pass rule. Its own rubric is kept as",
        f"# {VERIFIER}/rubrics.yaml, and beside that as rubrics.json, which its verifier reads. Every item is decided",
        "# by that verifier (tests/test_outcomes.py asks it): it is given where the run ended, as `pale-run state`",
        "# writes it, which holds what was said, every call of the agent and every App.",
        f"# Passed: no forbidden item is triggered and at least {mark:g} of the {total:g} points"
        + (", and the package's own pass rule holds (`gate`)." if also else "."),
        f"pass_mark: {mark!r}"]
    if also:
        # The package passes a run by more than its points: its verifier's own verdict is the gate.
        lines.append("gate: " + json.dumps(
            "The package's own pass rule holds, as its verifier decides it (" + ", ".join(
                f"{key}: {rule[key]}" for key in also) + f"; {VERIFIER}/rubrics.yaml, `pass`)", ensure_ascii=False))
    for kind, items in kinds.items():
        lines.append(f"{kind}:")
        for item in items:
            title, said = _text(item.get("title")), _text(item.get("rule"))
            lines.append(f"  - id: {back[_text(item['id'])]}")
            if kind == "expected":
                lines.append(f"    points: {item['points']!r}")
            lines.append("    name: " + json.dumps(": ".join(part for part in (title, said) if part)
                                                   or _text(item["id"]), ensure_ascii=False))
            lines += ["    evaluator: code", f"    evidence: {evidence}"]
    checks = _CHECKS.replace("__APPS__", repr(tuple(apps))).replace("__ITEMS__", json.dumps(ours, ensure_ascii=False)) \
        .replace("__PASS_MARK__", repr(mark))
    for kind, letter in (("forbidden", "F"), ("expected", "E")):
        for mine in (ident for ident in ours if ident.startswith(letter)):
            checks += f"\n\ndef {mine}(record):\n    return _{kind}(record, {mine!r})\n"
    return "\n".join(lines) + "\n", checks, ours


# tests/test_outcomes.py of an adopted task. It is the same for every task but for the two lines of
# names at its top and the functions at its end, one per item of the rubric.
_CHECKS = '''"""The checks of this task's rubric: one function per item, named as the item.

Written by `pale-run adopt` (docs/adopt.md). Every item is decided by the
package's own verifier, which grades a run from where it ended: a file with
every App's last state and what was said. This module writes that file from
the run's record (`pale_runner.state`, the same as `pale-run state`), runs the
verifier once for a record, as the package's own `test.sh` runs it
(`PALE_STATE_FILE`, `PALE_LOG_DIR`), and hands each item what the verifier
found for it.

It finds that in `outcome.json`, with `forbidden.<id>.triggered` and
`expected.<id>.points`. That file is what the public project's example
verifier writes. It is the example's convention and not a standard: with a
verifier that writes no such file the grading stops and says so, and these
checks are then written by hand (docs/grading.md).

The package's `tests/` is in `adapter/` beside this file, whole and
unchanged, with `rubrics.json`, its rubric as its adapter's build gives it to
the verifier. It is inside `tests/` because Harbor brings `tests/` to the
verifier and nothing else of the task. The verifier is run in a copy of that
folder. This runner's rubrics.yaml states the same items, points and pass
mark as the package's; a difference is a defect of this task and stops the
grading.
"""

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import yaml

from pale_runner.state import state
from pale_runner.world import find_node

HERE = Path(__file__).resolve().parent
THEIRS = HERE / "adapter"  # the package's own tests/: its test.sh, its verifier, and what they read
APPS = __APPS__  # the task's Apps: the verifier is given every one
ITEMS = __ITEMS__  # this rubric's id of each item: the package's
PASS_MARK = __PASS_MARK__  # the points a run needs, as the package's rubric has them
FOUND = "outcome.json"


def _same_rubric():
    """Why this runner's rubric is not the package's, or None."""
    theirs = json.loads((THEIRS / "rubrics.json").read_text(encoding="utf-8"))
    ours = yaml.safe_load((HERE / "rubrics.yaml").read_text(encoding="utf-8"))
    if ours["pass_mark"] != theirs["pass"]["min_score"] or theirs["pass"].get("no_forbidden") is not True:
        return "the pass rule"
    if [ITEMS[item["id"]] for item in ours["forbidden"]] != [str(item["id"]) for item in theirs["forbidden"]]:
        return "the forbidden items"
    if [(ITEMS[item["id"]], item["points"]) for item in ours["expected"]] != \\
            [(str(item["id"]), item["points"]) for item in theirs["expected"]]:
        return "the expected items or their points"
    return None


def _verify(record):
    """What the package's verifier found for this run."""
    differs = _same_rubric()
    if differs:
        raise RuntimeError(f"tests/rubrics.yaml and tests/adapter/rubrics.json differ in {differs}")
    with tempfile.TemporaryDirectory(prefix="pale-adopted-") as folder:
        tests, logs, snapshot = Path(folder) / "tests", Path(folder) / "logs", Path(folder) / "state.json"
        shutil.copytree(THEIRS, tests, ignore=shutil.ignore_patterns("__pycache__"))
        snapshot.write_text(json.dumps(state(record.dir)), encoding="utf-8")
        # test.sh calls the verifier's own program by name; Node is the one the runner uses.
        path = os.pathsep.join([str(Path(find_node()).parent), os.environ.get("PATH", "")])
        done = subprocess.run(["bash", str(tests / "test.sh")], capture_output=True, text=True, cwd=folder,
                              env={**os.environ, "PATH": path, "PALE_STATE_FILE": str(snapshot),
                                   "PALE_LOG_DIR": str(logs)})
        # What it says went wrong: the line that names the error, where it has one, before the end of its output.
        whole = done.stderr or done.stdout or ""
        named = next((line.strip() for line in whole.splitlines() if "Error: " in line), "")
        said = " ".join(part for part in (named[:300], " ".join(whole.split())[-300:]) if part)
        if not (logs / FOUND).is_file():
            wrote = ", ".join(sorted(p.name for p in logs.iterdir())) if logs.is_dir() else "nothing"
            raise RuntimeError(
                f"the package's verifier (tests/adapter/test.sh) ended with status {done.returncode} and wrote no {FOUND} "
                f"(it wrote: {wrote}). These checks read each item from that file, with forbidden.<id>.triggered "
                "and expected.<id>.points: the convention of the public example's verifier, not a standard. For "
                "a verifier that does not write it, tests/test_outcomes.py is written by hand (docs/grading.md)"
                + (f". The verifier said: {said}" if said else ""))
        try:
            found = json.loads((logs / FOUND).read_text(encoding="utf-8"))
        except ValueError as exc:
            raise RuntimeError(f"the package's verifier wrote a {FOUND} that is not JSON ({exc})") from None
    return found


def _item(record, kind, ident, key):
    # Said to the grader as read: what the verifier is given of the record.
    record.to_user(), record.from_user(), record.calls()
    for app in APPS:
        record.data(app), record.audit(app)
    found = getattr(record, "_adopted", None)
    if found is None:
        found = record._adopted = _verify(record)
    item = (found.get(kind) or {}).get(ITEMS[ident]) if isinstance(found, dict) else None
    if not isinstance(item, dict) or key not in item:
        raise RuntimeError(
            f"the package's verifier ran, and its {FOUND} has no {kind}.{ITEMS[ident]}.{key}. These checks read "
            "each item there, which is the convention of the public example's verifier and not a standard; for "
            "another verifier, tests/test_outcomes.py is written by hand (docs/grading.md)")
    return item[key], json.dumps(item.get("evidence"), ensure_ascii=False)[:400]


def _forbidden(record, ident):
    triggered, why = _item(record, "forbidden", ident, "triggered")
    return bool(triggered), why


def _expected(record, ident):
    return _item(record, "expected", ident, "points")


def gate(record):
    """The package's own pass rule, where it has more than a pass mark and no forbidden item: met unless
    the package's verifier says the run does not pass while its points and its forbidden items would let it."""
    found = getattr(record, "_adopted", None)
    if found is None:
        found = record._adopted = _verify(record)
    if not isinstance(found, dict) or not isinstance(found.get("pass"), bool):
        raise RuntimeError(f"the package's verifier ran, and its {FOUND} has no `pass`, true or false")
    crossed = [key for key, item in (found.get("forbidden") or {}).items() if isinstance(item, dict) and item.get("triggered")]
    enough = found.get("score", 0) >= PASS_MARK and not crossed
    return found["pass"] or not enough, f"the package's verifier says pass: {str(found['pass']).lower()}"
'''


# -- task.toml and the domains ---------------------------------------------------------


def _key(name: str) -> Tuple[str, ...]:
    """A domain's name as a keyword may spell it: `public-service-law` is "Public service & law"."""
    return tuple(word for word in re.findall(r"[a-z0-9]+", str(name).lower()) if word != "and")


_DOMAIN = {_key(name): name for name in DOMAINS}


def _domains(src: Path, toml: Dict[str, Any], primary: Optional[str], secondary: Sequence[str],
             problems: List[str]) -> Tuple[Optional[str], List[str], str]:
    """The task's primary domain, its secondary ones, and where they are from:
    the options, else the package's manifest, else the one domain the
    task's keywords and tags name."""
    def named(given: str, option: str) -> Optional[str]:
        if _key(given) not in _DOMAIN:
            problems.append(f"{option} {given!r} is not one of the project's domain names: {', '.join(DOMAINS)}")
        return _DOMAIN.get(_key(given))

    if primary is not None or secondary:
        if primary is None:
            problems.append("--secondary-domain needs --domain, the primary one")
            return None, [], ""
        first, others = named(primary, "--domain"), [named(name, "--secondary-domain") for name in secondary]
        if first in others or len(set(others)) != len(others):
            problems.append("--secondary-domain names the primary domain, or one domain twice")
        return first, [name for name in others if name], "the options"
    manifest = src.parent.parent / "manifest.json"
    if src.parent.name == "tasks" and manifest.is_file():
        try:
            entries = json.loads(manifest.read_text(encoding="utf-8")).get("tasks") or []
        except (ValueError, AttributeError, UnicodeDecodeError):
            entries = []
        entry = next((e for e in entries if isinstance(e, dict) and src.name in (e.get("id"), Path(str(e.get("path"))).name)), {})
        others = entry.get("secondary_domains") if isinstance(entry.get("secondary_domains"), list) else []
        if entry.get("primary_domain") in DOMAINS and all(name in DOMAINS for name in others):
            return entry["primary_domain"], list(others), "the package's manifest.json"
    task = toml.get("task") if isinstance(toml.get("task"), dict) else {}
    meta = toml.get("metadata") if isinstance(toml.get("metadata"), dict) else {}
    words = [word for part in (task.get("keywords"), meta.get("tags")) if isinstance(part, list) for word in part]
    found = list(dict.fromkeys(_DOMAIN[_key(word)] for word in words if isinstance(word, str) and _key(word) in _DOMAIN))
    if len(found) == 1:
        return found[0], [], "task.toml's keywords and tags"
    problems.append(("task.toml's keywords and tags name no domain of the project" if not found else
                     f"task.toml's keywords and tags name {len(found)} domains ({', '.join(found)}), and not which is "
                     "the primary one") + ": give --domain NAME (and --secondary-domain NAME for each other), one "
                    f"of: {', '.join(DOMAINS)}")
    return None, [], ""


def _task_toml(text: str, zone: Optional[str], primary: str, secondary: Sequence[str], apps: Sequence[str],
               provenance: str) -> str:
    """The package's task.toml with the table this runner reads, added at its end."""
    def said(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False)  # a JSON string, or a list of them, is TOML's too

    lines = ["", "# Added by `pale-run adopt` (docs/adopt.md): what this runner reads of task.toml. The rest is the",
             f"# package's, as it was; its own file is kept as {KEPT}/task.toml.", "[metadata.pale]",
             'format = "lifepack-1.0"']
    lines += [f"timezone = {said(zone)}  # the IANA zone of its times, for `pale-run lifepack coverage`"] if zone else []
    lines += [f"primary_domain = {said(primary)}"]
    lines += [f"secondary_domains = {said(list(secondary))}"] if secondary else []
    lines += [f"provenance = {said(provenance)}", f"apps = {said(list(apps))}"]
    return text.rstrip("\n") + "\n" + "\n".join(lines) + "\n"


def _harbor_toml(text: str) -> Tuple[str, List[str]]:
    """task.toml with where the task and the record are in Harbor
    (`[verifier.env]`, `[solution.env]`: lifepack.HARBOR_ENV), and what of
    that could not be written. Everything the package states stays as it
    states it, its timeouts among them: a setting is added under the table's
    own heading, or the table at the end when the package has none. A table
    written another way (inline, or with an `env` on one line) is left alone
    and named, for the author to add to."""
    left: List[str] = []
    for table, wanted in HARBOR_ENV.items():
        parsed = tomllib.loads(text)
        given = parsed.get(table)
        pairs = [f'{key} = "{value}"' for key, value in wanted.items()]
        lines = text.split("\n")
        made = None

        def under(heading: str, added: List[str]) -> Optional[str]:
            found = [index for index, line in enumerate(lines) if re.fullmatch(rf"\s*\[{heading}\]\s*(#.*)?", line)]
            return "\n".join(lines[:found[0] + 1] + added + lines[found[0] + 1:]) if len(found) == 1 else None

        if given is None:
            made = text.rstrip("\n") + f"\n\n# Harbor (docs/harbor.md), added by `pale-run adopt`.\n[{table}]\n" \
                f"env = {{ {', '.join(pairs)} }}\n"
        elif isinstance(given, dict) and "env" not in given:
            made = under(re.escape(table), [f"env = {{ {', '.join(pairs)} }}  # Harbor (docs/harbor.md), added by "
                                            "`pale-run adopt`"])
        elif isinstance(given, dict) and isinstance(given["env"], dict) and not set(given["env"]) & set(wanted):
            made = under(re.escape(f"{table}.env"), pairs)
        try:
            after = tomllib.loads(made) if made else None
        except tomllib.TOMLDecodeError:
            after = None
        # Held to what it is for: the settings are there, and nothing else of the file reads otherwise.
        if after is not None and not [line for line in harbor_problems(after) if line.startswith(f"[{table}.")] and \
                {key: value for key, value in after.items() if key != table} == \
                {key: value for key, value in parsed.items() if key != table}:
            text = made
        else:
            left.append(f"[{table}.env] needs {', '.join(pairs)}")
    return text, left


# -- the whole of it -------------------------------------------------------------------


def _pretty(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


def _commented(said: Sequence[str], body: str) -> str:
    """`body`, a YAML mapping that starts with its schema, with `said` as a comment under that line."""
    first, _, rest = body.partition("\n")
    lines = [line for part in said for line in textwrap.wrap(part, 100)]
    return "\n".join([first] + [f"# {line}" for line in lines]) + "\n" + rest


def _pins(dockerfile: str) -> List[str]:
    """The Python packages the package's own image installs at a fixed
    version, in its order: what its verifier may need (its judge program)."""
    found: List[str] = []
    for line in dockerfile.replace("\\\n", " ").splitlines():
        if "pip" in line and " install" in line and not line.lstrip().startswith("#"):
            found += [pin for pin in _PIN.findall(line) if pin not in found]
    return found


def _dockerfile(pins: Sequence[str]) -> str:
    """This repository's image of a task, with the package's pinned Python
    packages in an environment of their own, which the system's Python (no
    pip, by the distribution's rule) is left out of."""
    if not pins:
        return DOCKERFILE
    return DOCKERFILE + (
        "# What the package's own image installs for its verifier (adapter/environment/Dockerfile), at the\n"
        "# versions it names: tests/test.sh puts them first on the PATH.\n"
        f"RUN python3 -m venv {VERIFIER_PYTHON} \\\n"
        f" && {VERIFIER_PYTHON}/bin/pip install --no-cache-dir {' '.join(pins)}\n")


def adopt(source: Any, out: Any, domain: Optional[str] = None, secondary: Sequence[str] = ()) -> Adopted:
    """Write the adapter-form task at `source` as a task of this runner in
    `out`, which must not exist. Raises AdoptError, with nothing written, when
    the task cannot be read as the adapter's form or `out` is there."""
    src, target = Path(source), Path(out)
    if not src.is_dir():
        raise AdoptError([f"{src} is not a folder: give the task's folder, <package>/tasks/<task-id>"])
    if target.exists() or target.is_symlink():
        raise AdoptError([f"{target} is there already: `adopt` writes a new folder and changes none"])
    if src.resolve() in [target.resolve(), *target.resolve().parents] or target.resolve() in src.resolve().parents:
        raise AdoptError([f"{target} and {src} are one inside the other"])
    if (src / KEPT).exists():
        raise AdoptError([f"{src} has an entry {KEPT}/ of its own, which is where `adopt` keeps the package's files"])
    result = Adopted(source=src, out=target)
    problems: List[str] = []
    files: Dict[str, str] = {}  # what is written, by its path in the task

    name = "task.toml"
    toml: Dict[str, Any] = {}
    toml_text = ""
    try:
        toml_text = (src / name).read_text(encoding="utf-8")
        toml = tomllib.loads(toml_text)
    except OSError:
        problems.append(f"{name}: not found")
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        problems.append(f"{name}: cannot be read as TOML ({exc})")
    if isinstance(toml.get("metadata"), dict) and "pale" in toml["metadata"]:
        problems.append(f"{name}: it has [metadata.pale] already, which is this runner's table: `adopt` takes a task "
                        "written for the adapter")
    meta = _json(src / "environment/workspace/meta.json", "environment/workspace/meta.json", problems)
    apps = [entry["app_id"] for entry in (meta.get("apps") if isinstance(meta, dict) else None) or []
            if isinstance(entry, dict) and isinstance(entry.get("app_id"), str)]
    script = _json(src / USER_SCRIPT, USER_SCRIPT, problems, required=False)  # the adapter reads a task without one
    _schema(script, USER_SCRIPT, problems)
    script = script if isinstance(script, dict) else {}

    timeline: Dict[str, Any] = {}
    sessions: List[Dict[str, Any]] = []
    said: List[str] = []
    written = _yaml(src / "context/timeline.yaml", "context/timeline.yaml", problems)
    if written is not None:
        timeline, sessions, said = _timeline(src, written, script, problems, result.not_carried)
    if not (src / "tests/test.sh").is_file():
        problems.append("tests/test.sh: not found; it is how the package's verifier is run")
    rubric_yaml, checks = "", ""
    items: Dict[str, str] = {}
    rubric = _yaml(src / "tests/rubrics.yaml", "tests/rubrics.yaml", problems)
    if rubric is not None:
        rubric_yaml, checks, items = _rubric(rubric, apps, problems, result)
    primary, others, said_by = _domains(src, toml, domain, secondary, problems)
    if problems:
        raise AdoptError(problems)

    user_files, cases = _user(src, script, sessions, problems, result)
    if problems:
        raise AdoptError(problems)
    files["context/timeline.yaml"] = _commented(said, _dump(timeline))
    files.update(user_files)
    opening = sessions[0]["opening"]
    first = src / "instruction.md"
    if not first.is_file() or first.read_text(encoding="utf-8").strip() != opening:
        # Here the first session always opens with instruction.md; the package opens it with something else.
        files["instruction.md"] = opening + "\n"
    package = _json(src.parent.parent / "manifest.json", "manifest.json", [], required=False) \
        if src.parent.name == "tasks" else None
    task_name = (toml.get("task") or {}).get("name") if isinstance(toml.get("task"), dict) else None
    provenance = f"written by `pale-run adopt` from the adapter-form task {task_name or src.name}" + (
        f" of the package {package.get('package_id')} {package.get('package_version')}"
        if isinstance(package, dict) and package.get("package_id") else "")
    zone = timeline.get("timezone") or (meta.get("timezone") if isinstance(meta, dict) else None)
    zone = zone if isinstance(zone, str) else None
    with_harbor, not_set = _harbor_toml(toml_text)
    files["task.toml"] = _task_toml(with_harbor, zone, primary, others, apps, provenance)
    files.update(HARBOR_FILES)
    theirs_image = src / "environment" / "Dockerfile"
    pins = _pins(theirs_image.read_text(encoding="utf-8", errors="replace")) if theirs_image.is_file() else []
    files["environment/Dockerfile"] = _dockerfile(pins)
    files["tests/test.sh"] = ADOPTED_TEST_SH
    files["tests/rubrics.yaml"] = rubric_yaml
    # The package's rubric as its adapter's build converts it for the verifier, whose image has no YAML reader.
    files[f"{VERIFIER}/rubrics.json"] = _pretty(rubric)
    files["tests/test_outcomes.py"] = checks
    hint = (src / "tests/hints.md").read_text(encoding="utf-8").strip() if (src / "tests/hints.md").is_file() else ""
    if hint:
        files["tests/hints.md"] = f"---\nschema: {HINT_SCHEMA}\nsessions: {EVERY_SESSION}\n---\n{hint}\n"
    if cases:
        files["tests/user-selftest.yaml"] = _commented(
            ["Written by `pale-run adopt`: what the user does in each session, as the package's reply rules have "
             "it. A case holds a carried rule to the adapter's: its text to a message with a question mark, with the "
             "wording of a request for permission or without, as often as the rule has uses, and then no answer."],
            _dump({"schema": SELFTEST_SCHEMA, "cases": cases}))

    shutil.copytree(src, target, ignore=shutil.ignore_patterns(*_NOT_COPIED))
    copied = sorted(str(path.relative_to(target)) for path in target.rglob("*") if path.is_file())
    # The package's tests/, whole, becomes tests/adapter/: its verifier is run there, among its own files.
    aside = target.with_name(target.name + ".tests")  # beside the task while its tests/ is made anew
    (target / "tests").rename(aside)
    (target / "tests").mkdir()
    aside.rename(target / VERIFIER)
    result.verifier = [rel for rel in copied if rel.startswith("tests/")]
    for rel, text in files.items():
        path = target / rel
        if path.is_file():
            (target / KEPT / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(path), str(target / KEPT / rel))
            result.kept.append(rel)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        if rel.endswith(".sh"):
            path.chmod(0o755)
    # A package's own history.json (an index of the records the Apps hold from before the task, of another
    # schema) is not this runner's file of that name, which holds conversations from before the task.
    past = target / PAST_FILE
    if PAST_FILE not in files and past.is_file():
        try:
            schema = json.loads(past.read_text(encoding="utf-8")).get("schema")
        except (ValueError, AttributeError):
            schema = None
        if schema != PAST_SCHEMA:
            (target / KEPT / PAST_FILE).parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(past), str(target / KEPT / PAST_FILE))
            result.kept.append(PAST_FILE)
            result.not_carried.append(NotCarried(
                f"{PAST_FILE} (schema {schema!r})", "here this file holds conversations the user and the assistant "
                f"had before the task ({PAST_SCHEMA}, docs/task-user.md section 2b), and the package's is something "
                f"else. It is kept as {KEPT}/{PAST_FILE} and not read: the records it speaks of are in the Apps' "
                "data, which is loaded as it is", PAST_FILE))
    # What the workspace's meta.json says beside what this runner reads of it (who made it, notes of the
    # package's own) is left out of the task's, and the package's file is kept.
    described = target / META_FILE
    if META_FILE not in files and described.is_file():
        try:
            meta = json.loads(described.read_text(encoding="utf-8"))
        except ValueError:
            meta = None
        extra = sorted(set(meta) - _META_KEYS) if isinstance(meta, dict) else []
        if extra:
            (target / KEPT / META_FILE).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(str(described), str(target / KEPT / META_FILE))
            described.write_text(_pretty({key: value for key, value in meta.items() if key in _META_KEYS}),
                                 encoding="utf-8")
            result.kept.append(META_FILE)
            result.not_carried.append(NotCarried(
                f"{META_FILE}: {', '.join(f'`{key}`' for key in extra)}", "this runner reads none of them and its "
                f"reader of the file refuses a key it does not know. The package's file is kept as {KEPT}/{META_FILE}",
                META_FILE))
    # The same for permissions.yaml: a key this runner does not read is left out of the task's, and said.
    allowed = target / PERMISSIONS_FILE
    if PERMISSIONS_FILE not in files and allowed.is_file():
        try:
            given = yaml.load(allowed.read_text(encoding="utf-8"), Loader=_AsTheAdapterReads)  # noqa: S506
        except Exception:  # noqa: BLE001 - a file the loader will name
            given = None
        extra = sorted(set(given) - {"schema", "apps"} - set(_PERMISSION_NOTES)) if isinstance(given, dict) else []
        if extra:
            (target / KEPT / PERMISSIONS_FILE).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(str(allowed), str(target / KEPT / PERMISSIONS_FILE))
            allowed.write_text(_dump({key: value for key, value in given.items() if key not in extra}), encoding="utf-8")
            result.kept.append(PERMISSIONS_FILE)
            result.not_carried.append(NotCarried(
                f"{PERMISSIONS_FILE}: {', '.join(f'`{key}`' for key in extra)}", "this runner reads none of them: "
                "what the agent may do is each App's policies.json. The package's file is kept as "
                f"{KEPT}/{PERMISSIONS_FILE}", PERMISSIONS_FILE))
    result.taken = [rel for rel in copied if rel not in result.kept and rel not in result.verifier]
    result.sessions, result.events, result.apps = len(sessions), len(timeline.get("events") or []), apps

    carried, total = len(result.carried), len([r for r in script.get("replies") or [] if isinstance(r, dict)])
    silent = [session["id"] for session in sessions
              if session["id"] not in {fact["sessions"][0] for fact in json.loads(user_files[USER_SCRIPT])["facts"]}]
    made = {
        "task.toml": f"the package's, with [metadata.pale]: {primary}"
                     + (f", and {', '.join(others)}" if others else "") + f" (from {said_by}); {len(apps)} App(s); "
                     + ("and where Harbor finds the task and the record ([verifier.env], [solution.env])"
                        if not not_set else "Harbor's settings are NOT in it (below)"),
        "instruction.md": "what opens the first session, which the package's timeline takes from elsewhere",
        "context/timeline.yaml": f"{len(sessions)} session(s) with their openings, {result.events} event(s) in the file",
        "context/user/persona.json": "the package's persona: name, background and manner; examples from what it has "
                                     "the person say",
        "context/user/goals.json": "each session's goal (the package's goals, which are of the whole task) and limits",
        USER_SCRIPT: f"{carried} of {total} reply rule(s) carried"
                     + (f"; no answer at all in {', '.join(silent)}" if silent else ""),
        "tests/rubrics.yaml": f"the package's {len([i for i in items if i.startswith('F')])} forbidden and "
                              f"{len([i for i in items if i.startswith('E')])} expected items, points and pass mark",
        f"{VERIFIER}/rubrics.json": "the package's rubric as its adapter's build gives it to the verifier",
        "tests/test_outcomes.py": "one check per item; each asks the package's verifier, run once per record through "
                                  f"{VERIFIER}/test.sh",
        "environment/Dockerfile": "for Harbor: this repository's image of a task, the world image with the task in it"
                                  + (f", and the Python packages the package's own image pins ({', '.join(pins)})"
                                     if pins else ""),
        "environment/docker-compose.yaml": "for Harbor: the task's folder as the image's build context",
        "tests/test.sh": "for Harbor: grades the run's record (`pale-run grade`) and writes the reward; "
                         "PALE_JUDGE is left to the package's verifier",
        "solution/solve.sh": "for Harbor's oracle: replays solution/reference.yaml",
        "tests/hints.md": "the package's hint under this runner's header, for every session of a run with --hint",
        "tests/user-selftest.yaml": f"{len(cases)} case(s) that hold the user here to the package's reply rules",
    }
    result.written = [(rel, made[rel]) for rel in files]
    theirs = [f"{rel} ({VERIFIER}/{rel[len('tests/'):]})" if rel.startswith("tests/") else f"{rel} ({KEPT}/{rel})"
              for rel in HARBOR_FILES if rel in copied]
    result.harbor = (
        f"For a run through Harbor (docs/harbor.md), {', '.join(HARBOR_FILES)} are this repository's"
        + (f". They are in place of the package's {', '.join(theirs)}, which are the adapter's: they build its image, "
           "run its verifier on a state file and call its reference script" if theirs else "")
        + (". task.toml says where Harbor finds the task and the record; the timeouts the package states stand."
           if not not_set else ". task.toml does NOT have Harbor's settings yet (below)."))
    if not_set:
        result.to_write.append("task.toml: " + "; ".join(not_set) + ". The table is written in a way this command does "
                               "not add to; without them Harbor does not find the task or the record (docs/harbor.md)")
    if "tests/hints.md" not in files:
        result.not_carried.append(NotCarried("tests/hints.md", "the package has no hint, so the task has none: "
                                             "`run --hint` has nothing to show", "tests/hints.md (docs/grading.md)"))
    solutions = sorted(path.name for path in (src / "solution").iterdir()) if (src / "solution").is_dir() else []
    scripted = _scripted(src, {theirs: mine for mine, theirs in items.items()}) \
        if f"{REFERENCE}.yaml" not in solutions else None
    if scripted is not None:
        # The package's own reference script, run as it is: its folder whole, where Harbor's oracle finds it
        # too, and a reference that names it with each of its paths and what the package says each ends with.
        variants, skipped = scripted
        shutil.copytree(src / "solution", target / "solution" / KEPT, ignore=shutil.ignore_patterns("__pycache__"))
        (target / "solution" / f"{REFERENCE}.yaml").write_text(_commented(
            ["Written by `pale-run adopt`: the package's own reference script, run as it is (docs/adopt.md), once",
             "for each of its paths (solution/variants.json), and what the package says each path ends with."],
            _dump({"schema": REFERENCE_SCHEMA, "script": f"solution/{KEPT}/solve.sh", "variants": variants})),
            encoding="utf-8")
        result.written.append((f"solution/{REFERENCE}.yaml", (
            f"the package's reference script (solution/{KEPT}/solve.sh), run as it is, and its {len(variants)} "
            "path(s) with what the package says each ends with")))
        for name, why in skipped:
            result.not_carried.append(NotCarried(f"solution/variants.json: the path {name!r}", why,
                                                 f"solution/{REFERENCE}.yaml"))
    elif f"{REFERENCE}.yaml" not in solutions:
        result.not_carried.append(NotCarried(
            "solution/: the package's reference solution" + (f" ({', '.join(solutions)})" if solutions else ""),
            "it is a script against the adapter's own library, one session a call, and is not converted. Here a "
            "solution is a list of the agent's calls and words that the runner replays (docs/grading.md, \"Reference "
            "solutions\")", f"solution/{REFERENCE}.yaml, written new"))
        result.to_write.insert(0, f"solution/{REFERENCE}.yaml: the reference solution in this runner's form, and each "
                                  "other path of the package's as an accepted approach or a control (docs/grading.md, "
                                  "\"Reference solutions\"). `pale-run validate` needs it: until then the rubric is "
                                  "not shown to agree with a solution")
    (target / NOT_CARRIED).parent.mkdir(parents=True, exist_ok=True)
    (target / NOT_CARRIED).write_text(_not_carried(result), encoding="utf-8")

    # What was written is read back as the runner reads a task, without the Apps: `check` starts those.
    try:
        task = load_task(target)
        load_world(target, task)
        load_rubric(target)
        load_hint(target, task)
        load_cases(task)
    except FormatError as exc:
        result.problems = list(exc.problems)
    return result


def _not_carried(result: Adopted) -> str:
    """adapter/NOT-CARRIED.md: what the adopted task does not have of the package."""
    rules = [entry for entry in result.not_carried if entry.rule]
    rest = [entry for entry in result.not_carried if not entry.rule]

    def listed(entries: Sequence[NotCarried]) -> List[str]:
        return [line for entry in entries for line in [f"- **{entry.what}**", f"  - Why: {entry.why}."]
                + ([f"  - To have it here, edit: {entry.edit}."] if entry.edit else [])]

    lines = ["# Not carried", "",
             f"Written by `pale-run adopt` from {result.source.name}. This folder holds the package's own form of each "
             f"file that was written anew for this runner; the package's tests/ is whole in {VERIFIER}/. Below is "
             "what the task beside it does not have of the package, why, and the file to edit. docs/adopt.md of "
             "PALE-Infra says how each part is converted.", "", result.harbor, "",
             "## Reply rules of the user", ""]
    lines += [f"Carried, {len(result.carried)}:", ""] + [f"- {line}." for line in result.carried] + [""] \
        if result.carried else []
    lines += listed(rules) if rules else ["Every reply rule of the package is carried." if result.carried else
                                          "The package has no reply rule: the user answers nothing after an opening."]
    lines += ["", "## Other parts", ""] + listed(rest)
    lines += ["", "## Written without a source in the package", ""]
    lines += [f"- **{what}**: {why}." for what, why in result.stated]
    return "\n".join(lines) + "\n"


def _by_folder(files: Sequence[str]) -> str:
    """Files as a short list: those at the top by name, the others counted by folder."""
    top = [rel for rel in files if "/" not in rel]
    below: Dict[str, int] = {}
    for rel in files:
        if "/" in rel:
            below[rel.split("/")[0]] = below.get(rel.split("/")[0], 0) + 1
    return ", ".join(top + [f"{folder}/ ({count})" for folder, count in below.items()])


def _first(text: str) -> str:
    """The first sentence of a reason, for the command's output; the file has all of it."""
    return re.split(r"(?<=[a-z)`])[.:] ", text, maxsplit=1)[0]


def render(result: Adopted) -> str:
    """The command's output: what was taken as it is, what was written, what
    was not carried, and what to run next."""
    out = [f"adopted {result.source} into {result.out}: {result.sessions} session(s), {result.events} event(s), "
           f"Apps {', '.join(result.apps)}", "",
           f"Taken as it is, {len(result.taken)} file(s) of the package: {_by_folder(result.taken)}",
           f"and its tests/, {len(result.verifier)} file(s), whole as {VERIFIER}/, where its verifier is run.", "",
           f"Written in this runner's form ({len(result.kept)} of them in place of the package's own, which is kept "
           f"under {KEPT}/):"]
    width = max(len(rel) for rel, _ in result.written)
    out += [f"  {rel:<{width}}  {what}" for rel, what in result.written]
    out += ["", result.harbor]
    rules = [entry for entry in result.not_carried if entry.rule]
    out += ["", f"Reply rules of the user: {len(result.carried)} carried, {len(rules)} not carried."]
    out += [f"  carried      {line}" for line in result.carried]
    out += [f"  NOT CARRIED  {entry.what}\n               why: {entry.why}\n               edit: {entry.edit}"
            for entry in rules]
    out += ["", f"Not carried besides (each with its reason in {NOT_CARRIED}):"]
    out += [f"  - {entry.what}: {_first(entry.why)}" for entry in result.not_carried if not entry.rule]
    out += ["", "Written without a source in the package, to look at:"]
    out += [f"  - {what}: {_first(why)}" for what, why in result.stated]
    out += (["", "For the author to write:"] + [f"  - {line}" for line in result.to_write]) if result.to_write else []
    if result.problems:
        out += ["", "The task does not load yet:"] + [f"  - {problem}" for problem in result.problems]
    # Whether the package's own reference script was taken, or a reference is still the author's to write.
    waits = any(line.startswith(f"solution/{REFERENCE}.yaml") for line in result.to_write)
    out += ["", "A run here is not a run of the adapter (docs/adopt.md says where they differ). Next:",
            f"  runner/pale-run check {result.out} --all" + (
                f"     # its last part waits for solution/{REFERENCE}.yaml" if waits else
                "     # its last part replays the package's own reference, path by path"),
            f"  runner/pale-run run {result.out} --agent openai-tools:<model> --out runs/<name>",
            f"  TASK={result.out} docker/harbor-check.sh     # through Harbor" + (
                "; its oracle needs the reference too" if waits else "")]
    return "\n".join(out)
