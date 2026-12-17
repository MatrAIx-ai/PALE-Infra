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
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

import yaml

from pale_user.layout import read_yaml
from pale_user.schema import FormatError, UserTask
from pale_user.simulator import Simulator

from pale_runner.agent import NOTIFY_TOOL, WAIT_TOOL, WRITE_FIELDS, WRITE_FIELDS_HARNESS, Agent, Call, View
from pale_runner.grading import _FORBIDDEN_ID, Judge, Rubric, _number, grade
from pale_runner.memory import NONE
from pale_runner.session import RunOptions, run_task
from pale_runner.timeline import WorldSpec, load_world
from pale_runner.arrivals import SESSION as ARRIVAL_SESSION
from pale_runner.wakeups import SESSION as WAKEUP_SESSION, TOOL as WAKEUP_TOOL

SOLUTIONS = "solution"
REFERENCE = "reference"
NOTHING = "nothing"
SCHEMA = "pale.reference/0.1"
REPLAY = "replay.json"
DONE = ("ok", "committed")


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
    return dict(sorted(out.items(), key=lambda found: (found[0] != REFERENCE, found[1].control is not None)))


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
    agent: Agent = ReferenceAgent(reference) if reference else NothingAgent()
    longest = max((len(steps) for steps in reference.steps.values()), default=0) if reference else 0
    options = RunOptions(write_fields=WRITE_FIELDS_HARNESS, memory=NONE, max_steps=max(30, longest))
    result = run_task(task, spec, agent, simulator, out_dir, runtime_root, options=options, registry=registry, echo=echo)
    problems = agent.problems + agent.left_over(result) if isinstance(agent, ReferenceAgent) else []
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
            if control is not None:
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
        claim = ("doing nothing earns no points" if name == NOTHING else
                 "the reference earns a full score and crosses no forbidden line" if name == REFERENCE else
                 f"the control '{name}' does not pass{_declared(control)}" if control is not None else
                 f"the accepted approach '{name}' passes")
        proofs.append(Proof(name=name, claim=claim, problems=problems, grade=result, out=out))
    return proofs
