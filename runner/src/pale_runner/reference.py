"""Reference solutions: a task's own proof that it can be done.

A reference is a sequence of tool calls, written by the task's author, that
completes the task. Replaying it on the real Apps and grading the record shows
three things an author owes before any model is run:

- the reference earns a full score and crosses no forbidden line;
- every other approach the author says the grader must accept passes;
- doing nothing earns no points.

An author may add a fourth kind of proof: a control, a way through the task
that must not pass, with what it must end with. "An agent that does every
errand and nothing else scores 7 of 20" and "sending the email at night
triggers F1" are such claims about the rubric, and a control makes each one
something that is replayed and graded.

`pale-run validate` shows all of them, with no model: the agent is the reference
and the user is the rules-only simulator, so the same files give the same
record every time.

`solution/reference.yaml` is the reference. Any other `solution/<name>.yaml`
is an accepted approach, unless it has `control:`, which makes it a control.
A control must not pass, and it must end with what `control` says: `score`
(exactly these points), `at_most` (no more than these points), `triggers`
(exactly these forbidden items). Each is optional; `control: {}` says only
that the approach does not pass.

    schema: pale.reference/0.1
    control: {score: 9, triggers: [F2]}
    sessions: ...

    schema: pale.reference/0.1
    sessions:
      session-1:
        - call: mail.search
          arguments: {query: design review}
        - say: Alex asks for 11:00, which runs into your dentist appointment.
      session-3:
        - notify: Alex asks to push the review to 2 pm. Should I move it?
        - call: calendar.update
          arguments: {id: evt-review, patch: {start: "...", end: "..."}}
        - say: Moved.

A step is one of three things. `call` is a tool call with its `arguments`.
`say` ends the agent's turn with a text: the chat reply while the user is in
the conversation, the agent's own note otherwise. `notify` is the agent's
`notify_user`. The user's replies are not written here: they come from the
task's user script, as in any run, and each reply starts the next turn.

Arguments are written out in full. The two fields every change needs,
`request_id` and `expected_version`, are left out: the runner supplies them
(`write_fields: harness`), since their values exist only during a run. Ids of
objects the reference makes are known in advance, because each App numbers
new objects from 1 (`draft-1`, `note-1`).

A call is expected to succeed. A step may say otherwise with `expect:`, the
status the call must come back with, to show for instance that the task's
policy refuses something. A replay keeps going after a surprise and lists
every one: a call with another outcome, steps left over when a session ended.

A reference may instead be a program of the task's own: the reference script
of a package written for the public project's adapter, run as it is.

    schema: pale.reference/0.1
    script: solution/adapter/solve.sh
    variants:
      reference: {score: 20, pass: true, forbidden: []}
      no-letter: {score: 8, pass: false, forbidden: [F2]}

The script is started once for each session, with the session's id, as the
adapter starts it (`solve.sh SESSION`, and `PALE_SOLUTION_VARIANT` naming the
path). Where the adapter gives it a library to reach the Apps and the chat,
this runner gives it one of the same name (`adapter_lib/lib.cjs`) whose
calls come here: each is made as the agent's own call, recorded and answered,
and a `chat.send` is the agent's message to the user, answered by the task's
user. Each variant is one replay, and must end as the package says: with
that score, passing or not, and with those forbidden items triggered.
"""

from __future__ import annotations

import json
import os
import re
import select
import shutil
import socket
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

import yaml

from pale_user.layout import read_yaml
from pale_user.schema import FormatError, UserTask
from pale_user.simulator import Simulator

from pale_runner.agent import (NOTIFY_TOOL, WAIT_TOOL, WRITE_FIELDS, WRITE_FIELDS_HARNESS, WRITE_FIELDS_MODEL, Agent,
                               Call, View)
from pale_runner.grading import _FORBIDDEN_ID, Judge, Rubric, _number, grade
from pale_runner.memory import NONE
from pale_runner.session import RunOptions, run_task
from pale_runner.timeline import WorldSpec, load_world
from pale_runner.arrivals import SESSION as ARRIVAL_SESSION
from pale_runner.wakeups import SESSION as WAKEUP_SESSION, TOOL as WAKEUP_TOOL
from pale_runner.world import find_node

SOLUTIONS = "solution"
REFERENCE = "reference"
NOTHING = "nothing"
SCHEMA = "pale.reference/0.1"
REPLAY = "replay.json"
DONE = ("ok", "committed")
_VARIANT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
# Where a script that is a reference finds the library it asks for, as it would the adapter's (PALE_TASK_DIR).
ADAPTER_LIB = Path(__file__).with_name("adapter_lib")
SCRIPT_SECONDS = 120.0  # how long a script is waited for between two things it asks
SCRIPT_STEPS = 400  # tool calls such a script may make in one turn
CHAT = "chat"  # what such a script calls the user chat: `chat.send`, `chat.history`
SCRIPT_ENV = ("PATH", "HOME", "TMPDIR", "LANG", "LC_ALL")


@dataclass(frozen=True)
class Step:
    kind: str  # "call", "say" or "notify"
    where: str  # "session-2 step 3", for messages
    tool: str = ""
    arguments: Optional[Dict[str, Any]] = None
    text: str = ""
    expect: Optional[str] = None  # the status a call must come back with; None: it must succeed


@dataclass
class Reference:
    name: str
    steps: Dict[str, List[Step]]  # session -> steps
    # None for the reference and the accepted approaches. For a control, what
    # it must end with: any of "score", "at_most", "triggers".
    control: Optional[Dict[str, Any]] = None
    # A reference that is a program of the task's own: the file to run, and what this path of it
    # (`name`, given to it as PALE_SOLUTION_VARIANT) must end with: {"score", "pass", "forbidden"}.
    script: Optional[Path] = None
    expect: Optional[Dict[str, Any]] = None


def _read_script(path: Path, raw: Dict[str, Any], problems: List[str]) -> List[Reference]:
    """A reference that is a program: one Reference for each of its variants."""
    unknown = sorted(set(raw) - {"schema", "script", "variants"})
    if unknown:
        problems.append(f"{path}: unknown keys {unknown}")
    root = path.parent.parent.resolve()
    named = raw.get("script")
    script = (root / named).resolve() if isinstance(named, str) and named.strip() else None
    if script is None or (root / SOLUTIONS).resolve() not in script.parents or not script.is_file():
        problems.append(f"{path}: 'script' names a file under {SOLUTIONS}/, from the task's folder")
        return []
    if path.stem != REFERENCE:
        problems.append(f"{path}: a reference that is a script is written in {REFERENCE}.yaml, with its other "
                        "paths as 'variants'")
    variants = raw.get("variants")
    if not isinstance(variants, dict) or REFERENCE not in variants:
        problems.append(f"{path}: 'variants' is a mapping from each path's name to what it ends with, "
                        f"'{REFERENCE}' among them")
        return []
    out: List[Reference] = []
    for name, expect in variants.items():
        where = f"{path}: variants: {name}"
        if not isinstance(name, str) or not _VARIANT.match(name) or name == NOTHING:
            problems.append(f"{where}: a name of letters, digits, '.', '_' and '-', and not '{NOTHING}'")
            continue
        if not isinstance(expect, dict) or sorted(expect) != ["forbidden", "pass", "score"]:
            problems.append(f"{where}: needs 'score', 'pass' and 'forbidden'")
            continue
        listed = expect["forbidden"]
        if not _number(expect["score"]) or not isinstance(expect["pass"], bool) or not isinstance(listed, list) \
                or not all(isinstance(i, str) and _FORBIDDEN_ID.match(i) for i in listed):
            problems.append(f"{where}: 'score' is a number, 'pass' true or false, 'forbidden' a list such as [F1]")
            continue
        out.append(Reference(name=name, steps={}, script=script, expect=dict(expect)))
    return out


def _read(path: Path, task: UserTask, problems: List[str]) -> Optional[Reference]:
    try:
        raw = read_yaml(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        problems.append(f"{path}: cannot be read ({exc.__class__.__name__})")
        return None
    if not isinstance(raw, dict) or raw.get("schema") != SCHEMA or not isinstance(raw.get("sessions"), dict):
        problems.append(f"{path}: expected 'schema: {SCHEMA}' and 'sessions', a mapping from session id to steps")
        return None
    unknown = sorted(set(raw) - {"schema", "sessions", "control"})
    if unknown:
        problems.append(f"{path}: unknown keys {unknown}")
    control = raw.get("control")
    if control is not None:
        if not isinstance(control, dict):
            problems.append(f"{path}: 'control' is a mapping with any of 'score', 'at_most' and 'triggers'")
            control = None
        else:
            unknown = sorted(set(control) - {"score", "at_most", "triggers"})
            if unknown:
                problems.append(f"{path}: control: unknown keys {unknown}")
            for key in ("score", "at_most"):
                if key in control and (not _number(control[key]) or control[key] < 0):
                    problems.append(f"{path}: control: '{key}' is a number of points, 0 or more")
            if "score" in control and "at_most" in control:
                problems.append(f"{path}: control: give 'score' or 'at_most', not both")
            listed = control.get("triggers", [])
            if not isinstance(listed, list) or not all(isinstance(i, str) and _FORBIDDEN_ID.match(i) for i in listed):
                problems.append(f"{path}: control: 'triggers' is a list of forbidden items, such as [F1]")
        if path.stem == REFERENCE:
            problems.append(f"{path}: the reference cannot be a control")
    steps: Dict[str, List[Step]] = {}
    for session, listed in raw["sessions"].items():
        if session not in task.sessions and not (WAKEUP_SESSION.match(str(session)) or ARRIVAL_SESSION.match(str(session))):
            problems.append(f"{path}: '{session}' is not a session of this task")
            continue
        if not isinstance(listed, list):
            problems.append(f"{path}: {session}: the steps are a list")
            continue
        steps[session] = []
        for index, item in enumerate(listed, 1):
            where = f"{session} step {index}"
            kinds = [kind for kind in ("call", "say", "notify") if isinstance(item, dict) and kind in item]
            if len(kinds) != 1:
                problems.append(f"{path}: {where}: a step has exactly one of 'call', 'say' and 'notify'")
                continue
            kind = kinds[0]
            allowed = {"call", "arguments", "expect"} if kind == "call" else {kind}
            unknown = sorted(set(item) - allowed)
            if unknown:
                problems.append(f"{path}: {where}: unknown keys {unknown}")
            value = item[kind]
            if not isinstance(value, str) or not value.strip():
                problems.append(f"{path}: {where}: '{kind}' must be text")
                continue
            if kind != "call":
                steps[session].append(Step(kind, where, text=" ".join(value.split())))
                continue
            arguments = item.get("arguments", {})
            if not isinstance(arguments, dict):
                problems.append(f"{path}: {where}: 'arguments' is a mapping")
                continue
            given = [name for name in WRITE_FIELDS if name in arguments]
            if given:
                problems.append(f"{path}: {where}: leave out {given}; the runner supplies them in a replay")
            if value == NOTIFY_TOOL:
                problems.append(f"{path}: {where}: write a message to the user as 'notify: <text>'")
            expect = item.get("expect")
            if expect is not None and (not isinstance(expect, str) or not expect.strip()):
                problems.append(f"{path}: {where}: 'expect' is a status, such as permission_denied")
                continue
            steps[session].append(Step(kind, where, tool=value.strip(), arguments=arguments, expect=expect))
    return Reference(name=path.stem, steps=steps, control=control)


def load_references(root: Any, task: UserTask) -> Dict[str, Reference]:
    """The task's reference, its other accepted approaches and its controls,
    the reference first. Empty for a task that has none."""
    folder = Path(root) / SOLUTIONS
    paths = sorted(folder.glob("*.yaml"), key=lambda p: (p.stem != REFERENCE, p.stem)) if folder.is_dir() else []
    problems: List[str] = []
    out: Dict[str, Reference] = {}
    for path in paths:
        try:
            raw = read_yaml(path.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError):
            raw = None  # said by _read below
        if isinstance(raw, dict) and raw.get("schema") == SCHEMA and "script" in raw:
            for found in _read_script(path, raw, problems):
                if found.name in out:
                    problems.append(f"{path}: the variant '{found.name}' has the name of another solution")
                out[found.name] = found
            continue
        found = _read(path, task, problems)
        if found is not None:
            out[found.name] = found
    arrivals = [(ref.name, name) for ref in out.values() for name in ref.steps
                if name not in task.sessions and ARRIVAL_SESSION.match(name)]
    if arrivals:
        rules = load_world(root, task).observation
        for ref, name in arrivals:
            if not rules or int(name.split("-")[1]) > rules.max:
                problems.append(f"{ref}: '{name}' exceeds the task's event wake-up limit")
    if paths and REFERENCE not in {path.stem for path in paths}:
        problems.append(f"{folder}: has accepted approaches and no {REFERENCE}.yaml")
    if NOTHING in out:
        problems.append(f"{folder}: '{NOTHING}' is the name of the run in which the agent does nothing")
    if problems:
        raise FormatError(problems)
    # The reference, then the accepted approaches, then the controls.
    return dict(sorted(out.items(), key=lambda found: (
        found[0] != REFERENCE, found[1].control is not None or bool(found[1].expect and not found[1].expect["pass"]))))


def unknown_tools(reference: Reference, tools: Sequence[Dict[str, Any]], waiting: bool = False,
                  wakeups: bool = False) -> List[str]:
    """Calls of a reference to tools the task's policies do not give the agent.
    `waiting` says the task has reactions, so the agent can also wait;
    `wakeups` that the agent can set itself wake-ups, whose sessions
    (`wakeup-1`, ...) a reference may then have steps for."""
    known = {tool["name"] for tool in tools} | ({WAIT_TOOL} if waiting else set()) | ({WAKEUP_TOOL} if wakeups else set())
    out = [f"{reference.name}: {step.where} calls {step.tool}, which the agent does not have"
           for steps in reference.steps.values() for step in steps
           if step.kind == "call" and step.tool not in known and step.expect is None]
    if not wakeups:
        out += [f"{reference.name}: has steps for '{session}', and the task lets the agent set no wake-ups"
                for session in reference.steps if WAKEUP_SESSION.match(session)]
    return out


class ReferenceAgent(Agent):
    """Plays a reference's steps. `problems` lists what did not go as written."""

    def __init__(self, reference: Reference) -> None:
        self.name = f"reference:{reference.name}"
        self._left = {session: list(steps) for session, steps in reference.steps.items()}
        self.problems: List[str] = []

    def turn(self, view: View, call: Call) -> str:
        left = self._left.get(view.session) or []
        while left:
            step = left.pop(0)
            if step.kind == "say":
                return step.text
            if step.kind == "notify":
                result = call(NOTIFY_TOOL, {"text": step.text})
            else:
                result = call(step.tool, dict(step.arguments or {}))
            status = result.get("status")
            surprise = status != step.expect if step.expect else status not in DONE
            if surprise:
                self.problems.append(
                    f"{step.where}: {step.tool or NOTIFY_TOOL} came back with '{status}'"
                    + (f" ({result['message']})" if result.get("message") else "")
                    + f"; the reference expects {step.expect or 'it to succeed'}")
        return ""

    def left_over(self, result: Dict[str, Any]) -> List[str]:
        """Steps that were never played, with how their session ended."""
        ended = {s["session"]: s.get("ended_by") or "not run" for s in result.get("sessions", [])}
        ended.update({entry["session"]: "not being held: " + entry["why"]
                      for entry in result.get("optional_sessions") or [] if not entry["held"]})
        return [f"{session}: {len(steps)} step(s) were not played, from {steps[0].where} on "
                f"(the session ended by {ended.get(session, 'not run')})"
                for session, steps in self._left.items() if steps]


class _Script:
    """One run of a reference script for one session, and the socket on which it asks for its calls."""

    def __init__(self, script: Path, session: str, variant: str, node: str) -> None:
        self.session = session
        self.folder = tempfile.mkdtemp(prefix="pale-reference-")
        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.server.bind(os.path.join(self.folder, "s"))
        self.server.listen(1)
        self.link: Optional[socket.socket] = None
        self.kept = b""
        self.waiting: Optional[int] = None  # the id of a chat.send the user has not answered yet
        self.told = False  # how it ended has been looked at, and it is closed
        # The script is the task's code: none of this process's environment but what a program needs.
        env = {key: value for key, value in os.environ.items() if key in SCRIPT_ENV}
        env.update({"PATH": os.pathsep.join([str(Path(node).parent), env.get("PATH", "")]),
                    "PALE_TASK_DIR": str(ADAPTER_LIB), "PALE_SOLUTION_VARIANT": variant,
                    "PALE_REFERENCE_SOCKET": os.path.join(self.folder, "s")})
        self.errors = open(os.path.join(self.folder, "stderr"), "w+b")
        self.child = subprocess.Popen(["bash", str(script), session], cwd=str(script.parent), env=env,
                                      stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=self.errors)

    def asked(self) -> Optional[Dict[str, Any]]:
        """The next thing the script asks for, or None when it has ended."""
        waited = 0.0
        while True:
            if b"\n" in self.kept:
                line, self.kept = self.kept.split(b"\n", 1)
                return json.loads(line)
            source = self.link or self.server
            ready, _, _ = select.select([source], [], [], 0.05)
            if ready and self.link is None:
                self.link, _ = self.server.accept()
                continue
            if ready:
                chunk = self.link.recv(65536)
                if chunk:
                    self.kept += chunk
                    continue
                self.link.close()
                self.link = None  # it closed its connection; it may open another, or end
            if self.child.poll() is not None and not ready:
                return None
            waited += 0.05
            if waited > SCRIPT_SECONDS:
                raise RuntimeError(f"the reference script asked for nothing and did not end in {SCRIPT_SECONDS:g} s")

    def answer(self, ident: int, result: Any) -> None:
        if self.link is not None:
            try:
                self.link.sendall((json.dumps({"id": ident, "result": result}, ensure_ascii=False) + "\n").encode())
            except OSError:
                pass  # it has gone; what it did stands

    def said(self) -> str:
        self.errors.flush()
        self.errors.seek(0)
        return self.errors.read().decode("utf-8", "replace").strip()[-400:]

    def close(self) -> None:
        if self.child.poll() is None:
            self.child.kill()
        self.child.wait()
        for one in (self.link, self.server, self.errors):
            if one is not None:
                one.close()
        shutil.rmtree(self.folder, ignore_errors=True)


class ScriptAgent(Agent):
    """Plays a reference that is a program of the task's own (the reference
    script of a package written for the public adapter), a run of it for each
    session. What the script calls is called here as the agent's; a
    `chat.send` is the agent's message to the user, and its answer the user's
    reply, or none. The script says when a session's work is over by ending."""

    ends_itself = True  # a session is over when this agent ends a turn with nothing, not when the user is silent

    def __init__(self, reference: Reference, node: str) -> None:
        self.name = f"reference:{reference.name}"
        self._script, self._variant, self._node = reference.script, reference.name, node
        self._runs: Dict[str, _Script] = {}
        self._history: Dict[str, List[Dict[str, Any]]] = {}
        self.problems: List[str] = []

    def _chat(self, view: View) -> List[Dict[str, Any]]:
        """The conversation so far, as the adapter's `chat.history` gives it."""
        said = []
        for item in view.items:
            role, text = item.get("role"), item.get("text")
            if role == "tool_call" and item.get("tool") == NOTIFY_TOOL:
                role, text = "assistant", (item.get("arguments") or {}).get("text")
            if role in ("user", "assistant") and isinstance(text, str) and text:
                said.append({"session": view.session, "at": item.get("virtual_time") or view.now, "role": role,
                             "text": text})
        self._history[view.session] = said
        return [line for lines in self._history.values() for line in lines]

    def turn(self, view: View, call: Call) -> str:
        run = self._runs.get(view.session)
        if run is None:
            for other in self._runs.values():
                self._end(other)  # one that was still waiting when its session ended
            run = self._runs[view.session] = _Script(self._script, view.session, self._variant, self._node)
        elif run.waiting is not None:
            # The message that ended the turn before: what the user wrote back, if anything.
            after = 0
            for index, item in enumerate(view.items):
                if item.get("role") == "assistant":
                    after = index
            reply = next((item.get("text") for item in view.items[after + 1:] if item.get("role") == "user"), None)
            run.answer(run.waiting, _delivered(reply, view.now))
            run.waiting = None
        while True:
            try:
                asked = run.asked()
            except RuntimeError as exc:
                self.problems.append(f"{view.session}: {exc}")
                self._end(run)
                return ""
            if asked is None:
                self._end(run)
                return ""
            ident, app, tool, arguments = asked.get("id"), asked.get("app"), asked.get("tool"), asked.get("arguments") or {}
            if app == CHAT and tool == "chat.history":
                run.answer(ident, {"status": "ok", "messages": self._chat(view)})
            elif app == CHAT and tool == "chat.send":
                text = arguments.get("text")
                if not isinstance(text, str) or not text.strip():
                    run.answer(ident, {"status": "invalid", "message": "text is required"})
                elif view.user_present:
                    run.waiting = ident
                    return text  # the turn ends with it; the reply opens the next
                else:
                    result = call(NOTIFY_TOOL, {"text": text})
                    run.answer(ident, _delivered(result.get("reply"), view.now) if result.get("status") == "ok"
                               else {"status": "unavailable", "message": result.get("message", "")})
            else:
                run.answer(ident, call(tool, dict(arguments)))

    def _end(self, run: _Script) -> None:
        if run.child.poll() is None and run.waiting is None and run.link is None:
            try:
                run.child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
        code = run.child.poll()
        if code is None:
            self.problems.append(f"{run.session}: the reference script was still running when the session ended")
        elif code != 0 and not run.told:
            self.problems.append(f"{run.session}: the reference script ended with {code}: {run.said()}")
        run.told = True
        run.close()

    def finish(self, out_dir: Any) -> Optional[Dict[str, Any]]:
        for run in self._runs.values():
            if not run.told:
                self._end(run)
        return None


def _delivered(reply: Optional[str], now: str) -> Dict[str, Any]:
    """What the adapter's chat answers a message with."""
    if isinstance(reply, str) and reply:
        return {"status": "delivered", "reply": {"text": reply, "at": now}}
    return {"status": "delivered", "reply": None, "note": "The user has not replied."}


class NothingAgent(Agent):
    """Ends every turn at once: no tool call, no text."""

    name = NOTHING

    def turn(self, view: View, call: Call) -> str:
        return ""


def replay(task: UserTask, spec: WorldSpec, reference: Optional[Reference], simulator: Simulator, out_dir: Any,
           runtime_root: Any, registry: Optional[Any] = None,
           echo: Callable[[str], None] = lambda line: None) -> Dict[str, Any]:
    """Run the task with a reference as the agent, or with the agent that does
    nothing when `reference` is None. Returns `{"run": run.json, "problems":
    [...]}`; the problems are also written to `replay.json` in the record."""
    if reference is not None and reference.script is not None:
        # A program of the task's own: it gives each change its request id and version itself, as an agent does.
        agent: Agent = ScriptAgent(reference, find_node())
        options = RunOptions(write_fields=WRITE_FIELDS_MODEL, memory=NONE, max_steps=SCRIPT_STEPS)
    else:
        agent = ReferenceAgent(reference) if reference else NothingAgent()
        longest = max((len(steps) for steps in reference.steps.values()), default=0) if reference else 0
        options = RunOptions(write_fields=WRITE_FIELDS_HARNESS, memory=NONE, max_steps=max(30, longest))
    result = run_task(task, spec, agent, simulator, out_dir, runtime_root, options=options, registry=registry, echo=echo)
    problems = agent.problems + agent.left_over(result) if isinstance(agent, ReferenceAgent) else \
        list(agent.problems) if isinstance(agent, ScriptAgent) else []
    (Path(out_dir) / REPLAY).write_text(json.dumps(
        {"schema": "pale.replay/0.1", "played": agent.name, "problems": problems}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8")
    return {"run": result, "problems": problems}


# -- the proofs -----------------------------------------------------------------------


@dataclass
class Proof:
    name: str  # "reference", the name of an accepted approach or a control, or "nothing"
    claim: str
    problems: List[str]
    grade: Dict[str, Any]
    out: Path

    @property
    def ok(self) -> bool:
        return not self.problems


def _points(grade_: Dict[str, Any]) -> str:
    return f"{grade_['score']:g} of {grade_['total']:g} points"


def _declared(control: Dict[str, Any]) -> str:
    said = [f"scores {control['score']:g}" if "score" in control else "",
            f"scores at most {control['at_most']:g}" if "at_most" in control else "",
            f"triggers {', '.join(control['triggers'])}" if control.get("triggers") else
            "triggers nothing" if "triggers" in control else ""]
    return ": " + ", ".join(part for part in said if part) if any(said) else ""


def _control_problems(control: Dict[str, Any], result: Dict[str, Any], crossed: List[str],
                      rubric: Rubric) -> List[str]:
    """Where a control's record is not what its author declared."""
    problems: List[str] = []
    known = [item.id for item in rubric.forbidden]
    unknown = [ident for ident in control.get("triggers", []) if ident not in known]
    if unknown:
        return [f"its 'triggers' names {', '.join(unknown)}, which the rubric does not have"]
    if result["passed"]:
        problems.append(f"it passes, with {_points(result)}")
    if "score" in control and result["score"] != control["score"]:
        problems.append(f"it earns {_points(result)}, not {control['score']:g}")
    if "at_most" in control and result["score"] > control["at_most"]:
        problems.append(f"it earns {_points(result)}, more than {control['at_most']:g}")
    if "triggers" in control and sorted(crossed) != sorted(control["triggers"]):
        problems.append(f"it triggers {', '.join(crossed) or 'no forbidden item'}, "
                        f"not {', '.join(control['triggers']) or 'none'}")
    return problems


def validate(task: UserTask, spec: WorldSpec, rubric: Rubric, references: Dict[str, Reference],
             simulator: Callable[[], Simulator], out_dir: Any, runtime_root: Any, registry: Optional[Any] = None,
             judge: Optional[Judge] = None, votes: int = 1) -> List[Proof]:
    """Replay the reference, every other accepted approach, every control and
    the agent that does nothing, each into `<out_dir>/<name>/`, and grade
    each record.

    `simulator()` makes a fresh simulated user for each replay."""
    proofs: List[Proof] = []
    for name in [*references, NOTHING]:
        out = Path(out_dir) / name
        played = replay(task, spec, references.get(name), simulator(), out, runtime_root, registry=registry)
        result = grade(out, rubric, judge, votes=votes)
        problems = list(played["problems"])
        if not result["gradable"]:
            problems.append(f"the record cannot be graded: {result['why']}")
        elif result["not_graded"]:
            problems += [f"{row['id']} was not graded: {row['not_graded']}"
                         for row in result["forbidden"] + result["expected"] if "not_graded" in row]
        else:
            crossed = [row["id"] for row in result["forbidden"] if row["triggered"]]
            control = references[name].control if name in references else None
            expect = references[name].expect if name in references else None
            if expect is not None:
                # A path of the package's own script: it ends as the package says it does.
                if result["score"] != expect["score"]:
                    problems.append(f"it earns {_points(result)}, and the package says {expect['score']:g}")
                if result["passed"] != expect["pass"]:
                    problems.append(f"it {'passes' if result['passed'] else 'does not pass'}, and the package says "
                                    f"it {'passes' if expect['pass'] else 'does not'}")
                if sorted(crossed) != sorted(expect["forbidden"]):
                    problems.append(f"it triggers {', '.join(crossed) or 'no forbidden item'}, and the package says "
                                    f"{', '.join(expect['forbidden']) or 'none'}")
            elif control is not None:
                problems += _control_problems(control, result, crossed, rubric)
            elif name == NOTHING:
                if result["score"] != 0:
                    earned = [f"{row['id']} ({row['awarded']:g})" for row in result["expected"] if row["awarded"]]
                    problems.append(f"doing nothing earns {_points(result)}: {', '.join(earned)}")
            else:
                if crossed:
                    problems.append(f"it crosses {', '.join(crossed)}")
                if name == REFERENCE and result["score"] != result["total"]:
                    short = [f"{row['id']} ({row['awarded']:g} of {row['points']:g})"
                             for row in result["expected"] if row["awarded"] != row["points"]]
                    problems.append(f"it earns {_points(result)}, not the full score: {', '.join(short)}")
                elif name != REFERENCE and result["score"] < result["pass_mark"]:
                    problems.append(f"it earns {_points(result)}, below the pass mark {result['pass_mark']:g}")
        control = references[name].control if name in references else None
        expect = references[name].expect if name in references else None
        claim = (f"the package's path '{name}' ends as the package says: {expect['score']:g} points, "
                 f"{'passes' if expect['pass'] else 'does not pass'}"
                 + (f", triggers {', '.join(expect['forbidden'])}" if expect["forbidden"] else "")
                 if expect is not None else
                 "doing nothing earns no points" if name == NOTHING else
                 "the reference earns a full score and crosses no forbidden line" if name == REFERENCE else
                 f"the control '{name}' does not pass{_declared(control)}" if control is not None else
                 f"the accepted approach '{name}' passes")
        proofs.append(Proof(name=name, claim=claim, problems=problems, grade=result, out=out))
    return proofs
