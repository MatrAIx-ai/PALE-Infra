"""Command line for the runner.

    pale-run new <directory> [--name NAME]
        Make a new task from the template: a whole task that runs as it
        stands, for the author to replace one part at a time.

    pale-run adopt <task> --out DIR [--domain NAME] [--secondary-domain NAME ...]
        Write a task made for the public project's harbor-steps adapter as a
        task this runner runs, and say what was not carried.

    pale-run check <task> --runtime PATH
        Validate the task's files, load its data into the Apps and walk its
        timeline with no agent and no model. Shows what each session would find.

    pale-run run <task> --runtime PATH --agent PROVIDER:MODEL [--user PROVIDER:MODEL] --out DIR
        Run the task with a model as the agent and write the run's directory.

    pale-run batch <task>... --agent PROVIDER:MODEL [--agent ...] --runs N --jobs J --out DIR
        Run several tasks with several agents, each several times, side by side,
        and print a summary. `pale-run summary DIR` counts a batch again.

    pale-run report <run directory>
        Print what the record of a run says: calls, outcomes, changes in the Apps.

    pale-run verify <run directory>
        Check the record against itself and against Core's own audit.

    pale-run state <run directory> --out FILE
        Write where the run ended as one file: every App's last state and what
        was said. A verifier that grades from a state snapshot reads it.

    pale-run grade <run directory> [--judge PROVIDER:MODEL] [--judge-votes N]
        Grade the record against the task's rubric. `run` and `batch` do this
        themselves for a task that has one.

    pale-run qualify <batch directory>... [--roster MODEL ...]
        Compare the runs of one or more batches with the project's thresholds
        for a task's difficulty, for each task and each model. One model of
        the roster that meets them is enough.

    pale-run handin <task> --agent NAME:MODEL --out DIR [--runs N] [--package PKG]
        What the project asks for with a task, in one go: the task's own
        checks, the unhinted rollouts and the hinted run of one model, the
        thresholds, and the runs as the package's evidence.

    pale-run validate <task> [--out DIR]
        Show, with no model, that the task's reference earns a full score, that
        every other accepted approach passes, that every control ends as its
        author declared and that doing nothing earns none.

    pale-run replay <task> --out DIR [--approach NAME]
        Replay one reference solution and grade the record.

`--runtime` is a checkout of the project's public repository (the directory
that contains `runtime/`). It can also be given in PALE_RUNTIME.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any, List, Optional, Sequence

from pale_user.fading import Forgetting
from pale_user.claude_code import EFFORTS
from pale_user.llm import CLAUDE_CODE, EFFORT_PROVIDERS, LLMError, make_llm, parse_spec
from pale_user.layout import Layout
from pale_user.schema import FormatError, load_task
from pale_user.own import load_code
from pale_user.simulator import make_simulator

from pale_runner.agent import (WRITE_FIELDS_HARNESS, WRITE_FIELDS_MODEL, AccountGuard, Agent, ClaudeCodeAgent,
                               JsonLoopAgent, claude_program)
from pale_runner import __version__
from pale_runner.harness import (BUNDLED, EXEC, CommandAgent, expand, key_missing, parse_exec, server_said,
                                 shown_spec)
from pale_runner.outside import OUTSIDE, Desk, OutsideAgent, ask
from pale_runner.batch import SUMMARY, Job, label, plan, run_batch, summarize
from pale_runner.batch import render as batch_render
from pale_runner.rollout import export
from pale_runner.rollout import render as export_render
from pale_runner.agreement import SheetError
from pale_runner.agreement import agreement as judge_agreement
from pale_runner.agreement import render as agreement_render
from pale_runner.agreement import sheet as judge_sheet
from pale_runner.diff import DiffError, compare
from pale_runner.diff import render as diff_render
from pale_runner.course import may_not_be_held
from pale_runner.grading import GRADE, Judge, LLMJudge, Panel, evidence_problems, grade, load_rubric, reward, rubric_notes
from pale_runner.grading import render as grade_render
from pale_runner.hint import load_hint
from pale_runner.coverage import CoverageError, coverage
from pale_runner.coverage import render as coverage_render
from pale_runner.lifepack import (HARBOR_CHECKED, RUN_TYPES, LifePackError, add_evidence, check_package, pack,
                                  write_manifest)
from pale_runner.lifepack import steps as with_steps
from pale_runner.event_script import EventScriptError
from pale_runner.lint import author_notes
from pale_runner.qualify import PROJECT_ROSTER, qualified, qualify
from pale_runner.qualify import render as qualify_render
from pale_runner.reference import NOTHING, REFERENCE, load_references, replay, unknown_tools, validate
from pale_runner.page import render_page
from pale_runner.report import render, render_markdown
from pale_runner.scaffold import new_task
from pale_runner.adopt import AdoptError, adopt
from pale_runner.adopt import render as adopt_render
from pale_runner.state import StateError, write_state
from pale_runner.verify import render as verify_render
from pale_runner.memory import KINDS as MEMORY_KINDS
from pale_runner.memory import OWN as MEMORY_OWN
from pale_runner.session import MEMORY_FULL, MEMORY_NONE, MEMORY_TRANSCRIPTS, RunOptions, run_task
from pale_runner.reactions import NEXT_MESSAGE, takes, takes_problems, tool_problems
from pale_runner.timeline import TIMELINE, Scheduler, UserView, load_world, look_problems, version_problems
from pale_runner import failures
from pale_runner.world import World, WorldError, default_runtime, runtime_revision


LOOP_AUTO, LOOP_NATIVE, LOOP_JSON = "auto", "native", "json"


def _runtime(args: argparse.Namespace) -> str:
    path = args.runtime or default_runtime()
    if not path:
        raise SystemExit("no public runtime: run ./setup.sh, or give --runtime PATH (a checkout of the public "
                         "repository) or set PALE_RUNTIME")
    if runtime_revision(path).get("pinned") is False:
        # Said once, on stderr, and written to run.json as `runtime.pinned`.
        print(f"note: {path} is not at the commit in runtime.lock.json, which is the one the runner is tested against",
              file=sys.stderr)
    return path


def _load(path: str):
    task = load_task(path)
    return task, load_world(path, task)


def _judge(args: argparse.Namespace) -> Optional[Judge]:
    """One judge, or with --judge given three or more times (an odd number), a panel."""
    named = getattr(args, "judge", None) or []
    named = [named] if isinstance(named, str) else named
    if not named:
        return None
    if len(named) == 1:
        return LLMJudge(make_llm(named[0]))
    if len(named) < 3 or len(named) % 2 == 0:
        raise SystemExit("--judge is given once, or an odd number of times from three on: a panel's answer is "
                         "the majority of its votes")
    return Panel([LLMJudge(make_llm(spec)) for spec in named])


def _votes(args: argparse.Namespace) -> int:
    votes = getattr(args, "judge_votes", 1)
    if votes < 1 or votes % 2 == 0:
        raise SystemExit("--judge-votes is an odd number, 1 or more, so that there is always a majority")
    return votes


def _budget(args: argparse.Namespace) -> dict:
    """`--budget NAME=NUMBER`, given once for each limit."""
    out: dict = {}
    for given in args.budget or ():
        name, _, number = given.partition("=")
        try:
            out[name.strip()] = float(number)
        except ValueError:
            raise SystemExit(f"--budget is NAME=NUMBER, such as tool_calls=60 or cost_usd=2; got '{given}'") from None
        if not name.strip():
            raise SystemExit(f"--budget is NAME=NUMBER; got '{given}'")
    return out


def _hint(args: argparse.Namespace, path: str, task: Any):
    """The task's hint for a run made with --hint, else None."""
    if not args.hint:
        return None
    hint = load_hint(path, task)
    if hint is None:
        raise SystemExit(f"{path}: --hint was given and the task has no hint.yaml")
    return hint


# What `check --all` runs, in order, and the files an author changes when it fails.
EVERY_CHECK = (
    ("the user's side", "pale-user check", ("persona", "goals", "script", "past", "timeline")),
    ("the user's own cases", "pale-user selftest", ("selftest", "script")),
    ("the Apps and the timeline", "pale-run check", ("apps", "workspace", "permissions", "timeline")),
    ("the rubric against the solutions", "pale-run validate", ("rubric", "checks", "solutions")),
)


def _names(layout: Layout, parts: Sequence[str]) -> List[str]:
    """The files of these parts in the task's layout; a part the layout has not is left out."""
    out = []
    for part in parts:
        try:
            out.append(layout.name(part))
        except KeyError:
            pass
    return out


def _check_all(args: argparse.Namespace) -> int:
    """Every check a task has, one after the other, each with its own output,
    then a summary: what passed, what failed and which files to change. A part
    the task does not have yet (cases of the user's side, a rubric or a
    reference) is said to be missing, not failed. 0 when all pass; 3 when only
    items that need a judge stand open (as `validate`); else 1."""
    from pale_user import cli as user_cli

    layout = Layout.of(args.task)
    user = argparse.Namespace(task=args.task, model=None, reader=None, seed=0, case=None, verbose=False)
    # `keep`: where the replays of `validate` are kept (pale-run handin keeps them as evidence).
    proving = argparse.Namespace(**{**vars(args), "all": False, "user": None, "reader": None,
                                    "out": getattr(args, "keep", None)})
    missing = {
        "the user's own cases": None if layout.path("selftest").exists() else f"no {layout.name('selftest')}",
        "the rubric against the solutions": None if layout.path("rubric").exists() and (
            layout.path("solutions") / "reference.yaml").exists() else
            f"needs {layout.name('rubric')} and {layout.name('solutions')}/reference.yaml",
    }
    steps = {"pale-user check": lambda: user_cli.cmd_check(user), "pale-user selftest": lambda: user_cli.cmd_selftest(user),
             "pale-run check": lambda: cmd_check(proving), "pale-run validate": lambda: cmd_validate(proving)}
    every_file = _names(layout, [part for _, _, parts in EVERY_CHECK for part in parts]
                        + ["task", "instruction", "hint", "meta", "messaging"])
    rows = []
    for label, command, parts in EVERY_CHECK:
        print(f"\n== {label} ({command})", flush=True)
        if missing.get(label):
            print(f"not there yet: {missing[label]}")
            rows.append(("missing", label, missing[label]))
            continue
        said: List[str] = []  # the problems a check raised, to find the files they name
        try:
            code = steps[command]()
        except SystemExit as exc:
            code = 1 if exc.code is None or isinstance(exc.code, str) else exc.code
            if isinstance(exc.code, str):
                print(exc.code)
                said.append(exc.code)
        except FormatError as exc:
            said = list(getattr(exc, "problems", [str(exc)]))
            for problem in said:
                print(f"  - {problem}")
            code = 1
        except (WorldError, LLMError) as exc:
            print(f"error: {exc}")
            code = 1
        named = [name for name in dict.fromkeys(every_file) if any(name in problem for problem in said)]
        where = ", ".join(named or _names(layout, parts))
        rows.append(("ok", label, "") if code == 0 else
                    ("open", label, "items only a judge can grade: add --judge PROVIDER:MODEL") if code == UNDECIDED else
                    ("FAIL", label, f"see above; the files: {where}"))
    print(f"\nEvery check of {args.task}:")
    width = max(len(label) for _, label, _ in rows)
    for state, label, note in rows:
        print(f"  {state:<8}{label:<{width + 2}}{note}".rstrip())
    states = {state for state, _, _ in rows}
    return 1 if "FAIL" in states else UNDECIDED if "open" in states else 0


def cmd_check(args: argparse.Namespace) -> int:
    if getattr(args, "all", False):
        return _check_all(args)
    task, spec = _load(args.task)
    # The parts a task has for grading are read before anything is started.
    rubric, hint, references = load_rubric(args.task), load_hint(args.task, task), load_references(args.task, task)
    user_code = load_code(args.task)
    runtime = _runtime(args)
    revision = runtime_revision(runtime)
    print(f"task: {task.root}")
    print(f"runtime: {revision.get('runtime_version')} at {str(revision.get('commit', ''))[:7] or 'unknown commit'}")
    print(f"apps: {', '.join(spec.apps)}   start: {spec.start}   events: {len(spec.events)}")
    with tempfile.TemporaryDirectory(prefix="pale-check-") as state:
        world = World(runtime, run_id="check", state_dir=state, registry=args.registry)
        try:
            world.start(list(spec.apps), served=spec.served)
            wrong_version = version_problems(spec, world.app_versions())
            if wrong_version:
                raise FormatError(wrong_version)
            for app, one in spec.served.items():
                print(f"  {app} is served at {one.infra} (infra) and {one.agent} (agent)"
                      + (", started by the runner" if one.start else ""))
            for app, load in spec.apps.items():
                result = world.load(app, load, spec.start)
                print(f"  loaded {app}: {result.get('loaded')} records")
            world.start_messaging(spec.publishers)
            if spec.publishers:
                print("  publishers through Messaging: " + ", ".join(p["app_id"] for p in spec.publishers))
            world.open_agent()
            # Of an App the agent has only the window of (`screen`, `tools: false`), it has no tools.
            only_seen = spec.screen.without_tools if spec.screen else []
            agent_has = [tool for tool in world.agent_tools() if tool["app"] not in only_seen]
            print("  the agent may call: " + ", ".join(tool["name"] for tool in agent_has))
            notes = author_notes(task, spec, world.agent_tools()) + (
                rubric_notes(rubric, may_not_be_held(list(task.sessions), spec.endings, spec.gates)) if rubric else [])
            reference_tools = list(agent_has)
            if spec.screen:
                from pale_runner.screen import definitions, find_browser
                reference_tools.extend(definitions(spec.screen.apps))
                print("  the agent's screen has a window for: " + ", ".join(
                    app + (" (the window only, not its tools)" if app in only_seen else "") for app in spec.screen.apps))
                # A run needs it, so a missing browser is said here and not in the middle of one.
                print(f"  the screen's browser on this machine: {find_browser(world.node)}")
            if spec.wakeups and spec.wakeups.manage:
                from pale_runner.wakeups import MANAGEMENT
                reference_tools.extend(MANAGEMENT.values())
            if spec.observation:
                from pale_runner.arrivals import subscription_tools
                reference_tools.extend(subscription_tools(spec.observation, world.agent_tools()).values())
                print(f"  up to {spec.observation.max} event wake-ups ({spec.observation.mode})")
            wrong = [line for reference in references.values() for line in unknown_tools(reference, reference_tools, waiting=bool(spec.reactions),
                                                 wakeups=spec.wakeups is not None)]
            wrong += look_problems(task, UserView(world))
            wrong += [f"{TIMELINE}: {line}" for line in tool_problems(spec.conditions(), world.agent_tools())
                      + takes_problems(spec.reactions, world.agent_tools())]
            if rubric:
                wrong += [f"{Layout.of(args.task).name('rubric')}: {line}"
                          for line in evidence_problems(rubric, list(spec.apps))]
            if wrong:
                raise FormatError(wrong)
            if task.looks:
                print("  the user looks at: " + ", ".join(f"{look.app}.{look.collection} ({look.id})" for look in task.looks))
            scheduler = Scheduler(world, spec.events, due=spec.due)
            for rule in spec.due:
                print(f"  due, fired by the runner as time passes: {rule.words()}")
            for event in spec.events:
                for word, conditions in (("only if", getattr(event, "only_if", ())), ("unless", getattr(event, "unless", ()))):
                    if conditions:
                        print(f"  event {event.event_id} happens {word} the agent made "
                              + " and ".join(c.words() for c in conditions))
            for reaction in spec.reactions:
                print(f"  reaction {reaction.id}: {reaction.after // 60} min after {reaction.to.words()}, "
                      f"{reaction.app}, {reaction.operation}")
                taken = list(dict.fromkeys(takes(reaction.payload)))
                if taken:
                    print("    it takes from that call: " + ", ".join(taken))
                for word, conditions in (("only if", reaction.only_if), ("unless", reaction.unless)):
                    if conditions:
                        print(f"    it happens {word} by its time the agent made "
                              + " and ".join(c.words() for c in conditions))
            for found in spec.interjections:
                which = "" if found.count == 1 else f" ({found.count} such calls in all)"
                when = " and has then told them something, or ended its turn" if found.when == NEXT_MESSAGE else ""
                print(f"  interjection {found.id}: the user writes {found.say!r} when the agent makes "
                      f"{found.to.words()}{which}{when}")
            for gate in spec.gates:
                for word, conditions in (("only if", gate.only_if), ("unless", gate.unless)):
                    if conditions:
                        print(f"  {gate.session} is held {word} the agent made " + " and ".join(c.words() for c in conditions))
            if user_code is not None:
                print(f"  the user is played by the task's own code, {user_code.name}")
            if spec.reactions:
                print("  the agent is also given `wait`, to let time pass inside a session")
            if spec.wakeups:
                print(f"  the agent is also given `schedule_wakeup`, for up to {spec.wakeups.max} wake-ups")
                if spec.wakeups.manage:
                    print("  the agent can list, update and cancel its pending wake-ups")
            before, came = None, {}  # the session before, and the session each applied event came before
            optional, names = {gate.session for gate in spec.gates if gate.optional}, list(task.sessions)
            for name, info in task.sessions.items():
                opens = ""
                if name in optional:
                    # The walk goes to the session's time whatever the script says, so that its data is checked too.
                    after = task.sessions[names[names.index(name) + 1]] if name != names[-1] else None
                    try:
                        answer = scheduler.ask_opens(spec.event_script, name, info.at, before,
                                                     {"id": after.id, "at": after.at} if after else None, spec.start, [], came)
                    except EventScriptError as exc:
                        raise FormatError([f"{TIMELINE}: {exc}"]) from exc
                    opens = (f"  {spec.event_script.name}, asked with nothing done by the agent whether {name} is held: "
                             + ("no" if answer is None else f"yes, at {answer['at']}" if "at" in answer else "yes"))
                if spec.event_script is not None:
                    # Asked as in a run, of Apps nobody has acted in: what it makes of an agent that did nothing.
                    try:
                        made = scheduler.ask_script(spec.event_script, name, info.at, before, spec.start, [], came)
                    except EventScriptError as exc:
                        raise FormatError([f"{TIMELINE}: {exc}"]) from exc
                    before = {"id": name, "at": info.at}
                applied = scheduler.goto(info.at, label=name)
                came.update({event.event_id: name for event in applied})
                print(f"--- {name} at {info.at}, opened by {info.opened_by} ---")
                if opens:
                    print(opens)
                if spec.event_script is not None:
                    print(f"  {spec.event_script.name}, asked with nothing done by the agent: "
                          + (", ".join(event["id"] for event in made) or "no event"))
                for event in applied:
                    print(f"  event {event.event_id} ({event.what}) at {event.at}")
                for skipped in scheduler.skipped:
                    if skipped["during"] == name:
                        # With nobody acting, this is the world of an agent that did nothing.
                        print(f"  event {skipped['event_id']} at {skipped['at']}: refused by {skipped['app']} and "
                              f"skipped (if_rejected: skip): {skipped['why'] or skipped['status']}")
                clocks = world.clocks()
                print("  clocks: " + ", ".join(f"{app} {clock}" for app, clock in clocks.items()))
        finally:
            world.close()
    if rubric:
        print(f"rubric: {len(rubric.forbidden)} forbidden, {len(rubric.expected)} expected items, "
              f"{rubric.total:g} points, passed from {rubric.pass_mark:g}")
    if hint:
        print(f"hint: shown at the start of {', '.join(hint.sessions)} in a run made with --hint")
    if references:
        accepted = [name for name, found in references.items() if found.control is None]
        controls = [name for name, found in references.items() if found.control is not None]
        print(f"solutions: {', '.join(accepted)}" + (f"   controls: {', '.join(controls)}" if controls else "")
              + "   (pale-run validate replays and grades them)")
    missing = [name for name, part in (("a rubric", rubric), ("a hint", hint), ("a reference solution", references))
               if not part]
    if missing:
        print(f"not there yet: {', '.join(missing)}")
    print("OK: the data loads and the timeline can be walked to the last session.")
    if notes:
        print()
        print("For the author to look at (not errors; each may be what you mean):")
        for note in notes:
            print(f"  - {note}")
    return 0


def _agent(spec: str, loop: str, effort: Optional[str] = None, desk: Optional[Desk] = None) -> Agent:
    """The agent for `--agent PROVIDER:MODEL`.

    `native` lets the model call tools in its own way; today that exists for
    Claude models run through a signed-in Claude Code program. `json` asks any
    model for one step at a time as a JSON object. `exec:<command>` runs any
    harness as a program once per turn (docs/agent-interface.md). `effort` is passed to the
    provider (None: its default); it can be set for Claude models only.
    """
    if spec.startswith(OUTSIDE):
        if effort is not None:
            raise SystemExit("--agent-effort is for Claude models; an agent taken outside the runner sets its own")
        if desk is None:
            raise SystemExit("outside: is an agent whose turns another program takes: give --control DIR, where "
                             "that program asks for them (docs/agent-interface.md)")
        return OutsideAgent(spec[len(OUTSIDE):], desk, guard=AccountGuard(claude_program()))
    if spec.startswith(EXEC):
        if effort is not None:
            raise SystemExit("--agent-effort is for Claude models; a harness run with exec: sets its own")
        command = parse_exec(spec)
        if not command:
            raise SystemExit("exec: needs a command, for example exec:'python my_harness.py'")
        # A harness built on the Claude Code program meets that program's account address too.
        return CommandAgent(command, guard=AccountGuard(claude_program()))
    provider, model = parse_spec(spec)
    if effort is not None and provider not in EFFORT_PROVIDERS:
        raise SystemExit(f"--agent-effort can be set for {' and '.join(EFFORT_PROVIDERS)} models only, "
                         f"not for '{provider}'")
    if loop == LOOP_AUTO:
        loop = LOOP_NATIVE if provider == CLAUDE_CODE else LOOP_JSON
    if loop == LOOP_JSON:
        return JsonLoopAgent(make_llm(spec, effort=effort))
    if provider != CLAUDE_CODE:
        raise SystemExit(
            f"there is no native tool-calling agent for '{provider}' yet; use --loop json, "
            f"or {CLAUDE_CODE}:<model> for a Claude model"
        )
    return ClaudeCodeAgent(model, effort=effort)


def _forgets(args: argparse.Namespace) -> Optional[dict]:
    """`--user-forgets` alone, or with `CLEAR_DAYS,FAINT_DAYS`."""
    given = getattr(args, "user_forgets", None)
    if given is None:
        return None
    try:
        clear, faint = (float(part) for part in given.split(","))
        Forgetting(clear, faint)
    except ValueError:
        raise SystemExit("--user-forgets takes two numbers of days, CLEAR,FAINT, with 0 <= CLEAR <= FAINT "
                         f"(for example 2,30); got {given!r}") from None
    return {"clear_days": clear, "faint_days": faint}


def _pairs(given: Optional[List[str]], flag: str) -> dict:
    out = {}
    for pair in given or ():
        key, sep, value = pair.partition("=")
        if not sep or not key.strip():
            raise SystemExit(f"{flag} takes KEY=VALUE, got {pair!r}")
        out[key.strip()] = value.strip()
    return out


def _options(args: argparse.Namespace, seed: Optional[int] = None) -> RunOptions:
    return RunOptions(
        memory=args.memory, memory_options=_pairs(args.memory_option, "--memory-option"),
        memory_model=args.memory_model, embedder=args.embedder, write_fields=args.write_fields, max_steps=args.max_steps,
        seed=args.seed if seed is None else seed, agent_retries=args.retries,
        hidden_result_fields=tuple(args.hide_result_field or ()),
        trace_observations=getattr(args, "trace_observations", False),
        sessions=[s.strip() for s in args.sessions.split(",")] if args.sessions else None,
        budget=_budget(args), user_forgets=_forgets(args), tool_failures=_chance(getattr(args, "tool_failures", 0.0)),
    )


def _chance(given: float) -> float:
    if not 0 <= given < 1:
        raise SystemExit(f"--tool-failures is a chance from 0 to below 1, such as 0.1; got {given}")
    return given


def _why(session: dict) -> str:
    """The refused calls of a session by status, e.g. ": 2 permission_denied, 1 stale_version"."""
    counts: dict = {}
    for group in (session.get("refusals") or {}).values():
        for status, number in group.items():
            counts[status] = counts.get(status, 0) + number
    return ": " + ", ".join(f"{n} {status}" for status, n in sorted(counts.items())) if counts else ""


def _outcome(result: dict) -> List[str]:
    out = [f"status: {result['status']}" + (f" ({result['problem']})" if result.get("problem") else "")]
    for session in result["sessions"]:
        cost = (session.get("usage") or {}).get("cost_usd")
        out.append(
            f"  {session['session']}: ended by {session['ended_by']}; {session['agent_turns']} agent turns, "
            f"{session['tool_calls']} tool calls ({session['changes_committed']} changes made, "
            f"{session['calls_refused']} refused{_why(session)}), {session['user_messages']} user messages, "
            f"{session.get('agent_seconds', 0):.0f} s in the agent's turns"
            + (f", ${cost:.4f}" if cost is not None else "")
            + (f"; {session['agent_retries']} turn(s) started again" if session.get("agent_retries") else "")
            + (f"; notes {session['notes']}" if session["notes"] else "")
        )
        asked = session.get("asked") or {}
        if asked.get("messages") or session.get("notifications") or session.get("calls_failed_on_purpose"):
            out.append(
                f"    asked the user in {asked.get('messages', 0)} message(s), "
                f"{asked.get('again', 0)} thing(s) again after an answer"
                + (f", {asked['out_of_scope']} outside the scenario" if asked.get("out_of_scope") else "")
                + f"; {session.get('notifications', 0)} notification(s)"
                + (f"; {session['calls_failed_on_purpose']} call(s) failed on purpose"
                   if session.get("calls_failed_on_purpose") else ""))
        if session.get("out_of_patience"):
            lost = session["out_of_patience"]
            out.append(f"    the user ran out of patience: {lost['limit']} went past {lost['allowed']}; "
                       f"they {'left' if lost['then'] == 'leave' else 'stopped replying'}")
    budget = result.get("budget") or {}
    if budget.get("exhausted"):
        spent = budget["exhausted"]
        out.append(f"budget used up: {spent['limit']} reached {spent['spent']:g} of {spent['allowed']:g} in "
                   f"{spent['session']}, turn {spent['agent_turn']}; the agent had no further turn")
    if budget.get("turns_not_measured"):
        out.append(f"budget not fully kept: the agent did not report these for every turn: "
                   f"{budget['turns_not_measured']}")
    failed = failures.of_run(result)
    if failed:
        out.append("FAILED on the side of: " + ", ".join(failures.sources(failed))
                   + (" (the run is not evidence about the agent)" if result["faults"] else ""))
        out += failures.lines(failed)
    if result["faults"]:
        out.append(f"faults: {result['faults']}")
        if any(fault.endswith(":agent_format") for fault in result["faults"]):
            out.append("agent_format: the agent's model answered, but never with a step in the JSON loop's form; "
                       "this is the model's, not an outage (docs/running.md)")
    return out


def _graded(out: Any, rubric: Any, args: argparse.Namespace) -> List[str]:
    """Grade a finished run of a task that has a rubric; the lines to print."""
    if rubric is None:
        return []
    return ["", "Grade (also in grade.json):", grade_render(grade(out, rubric, _judge(args), votes=_votes(args)))]


def cmd_run(args: argparse.Namespace) -> int:
    task, spec = _load(args.task)
    rubric, hint = load_rubric(args.task), _hint(args, args.task, task)
    runtime = _runtime(args)
    options = _options(args)
    _votes(args)
    # A run another program drives (outside.py): it is told how the run ended, whatever happens here.
    desk = Desk(args.control) if args.control else None
    result: dict = {"status": "failed", "faults": ["runner_error"]}
    try:
        try:
            options.check(task)
            agent = _agent(args.agent, args.loop, args.agent_effort, desk)
            simulator = make_simulator(task, args.user, args.reader)
            result = run_task(
                task, spec, agent, simulator, args.out, runtime, options=options, registry=args.registry,
                echo=lambda line: print(line, flush=True), hint=hint, pace=desk,
            )
        except ValueError as exc:
            result["problem"] = str(exc)
            raise SystemExit(str(exc)) from None
        print()
        print("\n".join(_outcome(result) + _graded(args.out, rubric, args)))
        print(f"record: {args.out}", flush=True)
    finally:
        if desk is not None:
            desk.finish(result)
            desk.close()
    return 0 if result["status"] == "completed" and not result["faults"] else 1


def cmd_report(args: argparse.Namespace) -> int:
    if args.html and args.markdown:
        print("error: --html and --markdown are two ways to write a run; name one", file=sys.stderr)
        return 2
    if args.html:
        print(render_page(args.run_dir), end="")
    elif args.markdown:
        print(render_markdown(args.run_dir, brief=args.brief), end="")
    else:
        print(render(args.run_dir))
    return 0


def cmd_control(args: argparse.Namespace) -> int:
    """One question of a driver to a run started with --control (outside.py); the reply is printed."""
    request: dict = {"op": args.operation}
    if args.answer:
        if args.operation != "next":
            raise SystemExit("--answer goes with next")
        try:
            request["answer"] = json.loads(Path(args.answer).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            request["answer"] = {"error": f"the result could not be read: {exc.__class__.__name__}"}
    reply = ask(args.directory, request, args.timeout)
    print(json.dumps(reply, ensure_ascii=False))
    return 0 if reply.get("state") not in ("gone", "error") else 2


def cmd_batch(args: argparse.Namespace) -> int:
    runtime = _runtime(args)
    _votes(args)
    try:
        jobs = plan(args.tasks, args.agent, args.runs, args.out)
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    if any(spec.startswith(OUTSIDE) for spec in args.agent):
        raise SystemExit("outside: is driven by another program, one run at a time: use pale-run run --control")
    if args.memory == MEMORY_OWN and not all(spec.startswith(EXEC) for spec in args.agent):
        # Said before any run is started, not by each run of such an agent.
        raise SystemExit("--memory own is the memory an agent's own program keeps: every --agent must be exec:<command>")
    # Problems in a task's files stop the batch before any model is called.
    for path in args.tasks:
        task, _ = _load(path)
        load_rubric(path)
        _hint(args, path, task)
        try:
            _options(args).check(task)
        except ValueError as exc:
            raise SystemExit(f"{path}: {exc}") from None

    def start(job: Job) -> dict:
        task, spec = _load(job.task)
        # Each run has its own agent and its own simulated user. Runs of one
        # task and agent differ in their seed, which is written to run.json.
        with (job.out / "transcript.txt").open("w", encoding="utf-8") as transcript:
            def echo(line: str) -> None:
                transcript.write(line + "\n")
                transcript.flush()

            result = run_task(task, spec, _agent(job.agent, args.loop, args.agent_effort), make_simulator(task, args.user, args.reader),
                              job.out, runtime, options=_options(args, seed=args.seed + job.number - 1),
                              registry=args.registry, echo=echo, hint=_hint(args, job.task, task))
            echo("")
            for line in _outcome(result) + _graded(job.out, load_rubric(job.task), args):
                echo(line)
        return result

    print(f"{len(jobs)} runs: {len(args.tasks)} task(s) x {len(args.agent)} agent(s) x {args.runs}, "
          f"{args.jobs} at a time, under {args.out}", flush=True)
    refused = run_batch(jobs, start, workers=args.jobs, resume=args.resume, echo=lambda line: print(line, flush=True))
    if refused:
        print("\nSTOPPED: the model's server refused the key or the account (no credit left, or a key that is not "
              "valid), so the runs not yet started were not started. With the account put right, the same command "
              "with --resume makes the runs that are missing; remove the stopped run's folder first to make it again.",
              flush=True)
    summary = summarize(args.out)
    print()
    print(batch_render(summary))
    print(f"summary: {Path(args.out) / SUMMARY}")
    made = sum(group["runs"] for group in summary["groups"])
    clean = sum(group["clean"] for group in summary["groups"])
    return ACCOUNT_REFUSED if refused else 0 if made == len(jobs) and clean == made else 1


def cmd_summary(args: argparse.Namespace) -> int:
    print(batch_render(summarize(args.out)))
    return 0


def cmd_qualify(args: argparse.Namespace) -> int:
    missing = [out for out in args.outs if not Path(out).is_dir()]
    if missing:
        raise SystemExit(f"not a directory: {', '.join(missing)}")
    result = qualify(args.outs, args.roster)
    print(qualify_render(result))
    if args.out:
        Path(args.out).write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"written to {args.out}")
    return 0 if qualified(result) else 1


def cmd_handin(args: argparse.Namespace) -> int:
    """What the project asks for with a task, made in one go: the task's own
    checks, the unhinted rollouts of one model, the hinted run of the same
    model, the comparison with the thresholds and, for a task in a package,
    the runs as its evidence. Each step is the command that exists for it,
    with the same output; a step that fails stops what depends on it. 0 when
    the task qualifies with this model."""
    task, _ = _load(args.task)
    if load_hint(args.task, task) is None:
        raise SystemExit(f"{args.task}: the task has no hint, and the rules ask for a hinted run of the same model "
                         f"({Layout.of(args.task).name('hint')})")
    out, shared = Path(args.out), vars(args)
    name = label(shown_spec(args.agent))
    package = Path(args.package) if args.package else Path(args.task).resolve().parent.parent
    in_package = (package / "tasks" / Path(args.task).resolve().name).is_dir() and (
        bool(args.package) or (package / "manifest.json").is_file())
    if args.package and not in_package:
        raise SystemExit(f"{args.package}: no tasks/{Path(args.task).resolve().name} in it")

    roster = args.roster or list(PROJECT_ROSTER)
    if args.agent not in roster and re.split(r"[:\s]", args.agent)[-1] not in roster:
        # Said before a model is paid for. A model the provider reports under a roster's id still counts.
        print(f"note: {args.agent} names no model of the roster ({', '.join(roster)}). Its runs are made and "
              "reported; they qualify the task only if the provider reports one of those models as answering. "
              "--roster MODEL names another roster.\n", flush=True)
    print("== 1. The task's own checks (pale-run check --all)", flush=True)
    checked = _check_all(argparse.Namespace(**{**shared, "all": True, "keep": str(out / "validation")}))
    if checked not in (0, UNDECIDED):
        print("\nSTOPPED: the task does not pass its own checks; no model was called.")
        return 1

    def batch_of(folder: str, hinted: bool, runs: int) -> int:
        return cmd_batch(argparse.Namespace(**{**shared, "tasks": [args.task], "agent": [args.agent], "runs": runs,
                                               "out": str(out / folder), "hint": hinted}))

    print(f"\n== 2. {args.runs} unhinted rollout(s) of {args.agent} (pale-run batch)", flush=True)
    if batch_of("unhinted", False, args.runs) == ACCOUNT_REFUSED:
        return ACCOUNT_REFUSED  # said by the batch; nothing further is paid for or compared
    print(f"\n== 3. The hinted run of {args.agent} (pale-run batch --hint)", flush=True)
    if batch_of("hinted", True, 1) == ACCOUNT_REFUSED:
        return ACCOUNT_REFUSED

    print("\n== 4. The project's thresholds (pale-run qualify)", flush=True)
    result = qualify([out / "unhinted", out / "hinted"], args.roster)
    print(qualify_render(result))
    (out / "qualification.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print("\n== 5. The evidence (pale-run lifepack evidence)", flush=True)
    runs = [(f"{kind}-{name}-{run.parent.name}", run.parent) for kind in ("unhinted", "hinted")
            for run in sorted((out / kind).glob("*/*/*/run.json"))]
    runs += [(f"validation-{run.parent.name}", run.parent) for run in sorted((out / "validation").glob("*/run.json"))]
    if not in_package:
        print(f"not written: {args.task} is not a task of a package (docs/lifepack.md). The {len(runs)} records are "
              f"under {out}; with the task in <package>/tasks/, run this again with --package <package> --resume.")
    else:
        ident = Path(args.task).resolve().name
        index = package / "demo" / ident / "evidence" / "manifest.json"
        # Runs that are there already stay as they are: the replays, when another model was handed in
        # before, and this model's own runs, when the command is started again with --resume.
        there = {entry["run_id"] for entry in json.loads(index.read_text(encoding="utf-8"))["runs"]} \
            if index.is_file() else set()
        new = [(i, run) for i, run in runs if i not in there]
        try:
            kept = add_evidence(package, ident, [run for _, run in new], scored=True, ids=[i for i, _ in new])
            if (package / "manifest.json").is_file():
                write_manifest(package, _runtime(args))  # files were added
            print(f"demo/{ident}/evidence/manifest.json: {len(kept['runs'])} run(s); {len(new)} added now, "
                  f"{len(runs) - len(new)} of this command's were there already. Still yours to write: "
                  f"demo/{ident}/evidence/failure-analysis.md")
        except LifePackError as exc:
            print(f"not written: {exc}")

    print("\n== In all", flush=True)
    verdict = result["tasks"][0]["verdict"] if result["tasks"] else "open"
    print(f"  the task's own checks: {'passed' if checked == 0 else 'items only a judge can grade stand open'}")
    print(f"  with {args.agent}: {verdict.upper()}   (the reasons are under 4; {out / 'qualification.json'})")
    print(f"  the records: {out}/unhinted, {out}/hinted, {out}/validation; a run as a page: "
          f"pale-run report <run> --html")
    print("  not made here: the run through Harbor (docs/harbor.md), and the failure analysis")
    return 0 if checked == 0 and qualified(result) else 1


def cmd_export(args: argparse.Namespace) -> int:
    missing = [out for out in args.outs if not Path(out).is_dir()]
    if missing:
        raise SystemExit(f"not a directory: {', '.join(missing)}")
    result = export(args.outs, args.out, hinted=args.hinted, replays=args.replays, not_clean=args.not_clean,
                    passed=args.passed, min_percent=args.min_percent, requests=args.requests)
    print(export_render(result))
    for row in result["left_out"]:
        print(f"    {row['run']}: {row['why']}")
    return 0 if result["written"] else 1


def cmd_grade(args: argparse.Namespace) -> int:
    run = Path(args.run_dir)
    task = args.task or json.loads((run / "run.json").read_text(encoding="utf-8"))["task"]
    rubric = load_rubric(task)
    if rubric is None:
        raise SystemExit(f"{task}: the task has no {Layout.of(task).name('rubric')} "
                         "(give the task with --task if it has moved)")
    result = grade(run, rubric, _judge(args), votes=_votes(args))
    print(grade_render(result))
    print(f"grade: {run / GRADE}")
    if args.reward:
        earned = reward(result)
        if earned is None:
            print(f"no reward written to {args.reward}: the grade has no score to give "
                  "(not graded, or items left open)", file=sys.stderr)
            return 1
        Path(args.reward).parent.mkdir(parents=True, exist_ok=True)
        Path(args.reward).write_text(json.dumps(earned) + "\n", encoding="utf-8")
        print(f"reward: {args.reward} {json.dumps(earned)}")
    return 0 if result["gradable"] and not result["not_graded"] else 1


def _proving(args: argparse.Namespace, graded: bool = True):
    """What `validate` and `replay` need of a task, or the reason they cannot run.
    `replay` needs no rubric (graded=False): in Harbor the oracle replays the
    reference before the verifier brings tests/, and the run is graded then."""
    task, spec = _load(args.task)
    rubric, references = load_rubric(args.task), load_references(args.task, task)
    layout = Layout.of(args.task)
    missing = ([f"{layout.name('rubric')} with {layout.name('checks')}"] if rubric is None and graded else []) \
        + ([f"solution/{REFERENCE}.yaml"] if not references else [])
    if missing:
        raise SystemExit(f"{args.task}: needs {', and '.join(missing)}")
    return task, spec, rubric, references


UNDECIDED = 3  # `validate` without a judge, for a task whose items need one
ACCOUNT_REFUSED = 4  # `batch` and `handin`: the model's server refused the key or the account


def cmd_validate(args: argparse.Namespace) -> int:
    task, spec, rubric, references = _proving(args)
    runtime = _runtime(args)
    with tempfile.TemporaryDirectory(prefix="pale-validate-") as scratch:
        out = args.out or scratch
        proofs = validate(task, spec, rubric, references, lambda: make_simulator(task, args.user, args.reader),
                          out, runtime, registry=args.registry, judge=_judge(args), votes=_votes(args))
        for proof in proofs:
            print(f"{'ok  ' if proof.ok else 'FAIL'} {proof.claim}"
                  + (f" ({proof.grade['score']:g} of {proof.grade['total']:g})" if proof.grade["gradable"] else ""))
            for problem in proof.problems:
                print(f"       {problem}")
    if args.out:
        print(f"records: {args.out}/<{'|'.join(proof.name for proof in proofs)}>/")
    failed = [proof.name for proof in proofs if not proof.ok]
    if not failed:
        print("VALID: the rubric and the task's solutions agree.")
        return 0
    # Without a judge, items that ask it a question are left open. When that is
    # all that stands in the way, the task is not shown invalid: it is not
    # decided, and is validated with --judge (exit 3, which CI, having no
    # model, reads as "skipped").
    open_only = all(proof.ok or all(" was not graded: " in problem for problem in proof.problems) for proof in proofs)
    if open_only and _judge(args) is None:
        print(f"NOT DECIDED without a judge: {', '.join(failed)} have items only a judge can grade. "
              "Validate with --judge PROVIDER:MODEL.")
        return UNDECIDED
    print(f"NOT VALID: {', '.join(failed)}.")
    return 1


def cmd_replay(args: argparse.Namespace) -> int:
    task, spec, rubric, references = _proving(args, graded=False)
    if args.approach not in references and args.approach != NOTHING:
        raise SystemExit(f"{args.task}: no solution/{args.approach}.yaml; there is {', '.join(references)}, "
                         f"and '{NOTHING}' for the agent that does nothing")
    played = replay(task, spec, references.get(args.approach), make_simulator(task, args.user, args.reader), args.out,
                    _runtime(args), registry=args.registry, echo=lambda line: print(line, flush=True))
    print()
    print("\n".join(_outcome(played["run"]) + _graded(args.out, rubric, args)))
    for problem in played["problems"]:
        print(f"not as written: {problem}")
    print(f"record: {args.out}")
    return 0 if not played["problems"] and played["run"]["status"] == "completed" else 1


def cmd_lifepack(args: argparse.Namespace) -> int:
    """LifePack packages (lifepack.py)."""
    try:
        if args.action == "pack":
            runtime = args.runtime or default_runtime()
            done = pack(args.task, args.package, task_id=args.id, runtime=runtime or None)
            for source, target in sorted(done["placed"].items()):
                print(f"  {source} -> {target}")
            print(f"not carried over: {'; '.join(done['lost'])}")
            print(f"packed {done['task']} into {args.package}/{done['path']}; write the manifest with "
                  f"`pale-run lifepack manifest {args.package}`")
            return 0
        if args.action == "manifest":
            written = write_manifest(args.package, _runtime(args), package_id=args.id, package_version=args.version,
                                     harbor=args.harbor)
            print(f"{args.package}/manifest.json: {len(written['tasks'])} task(s), {len(written['files'])} files, "
                  f"dependencies {', '.join(d['id'] for d in written['dependencies'])}")
            return 0
        if args.action == "coverage":
            try:
                found = coverage(args.task, timezone=args.timezone)
            except CoverageError as exc:
                print(f"error: {exc}", file=sys.stderr)
                return 2
            print(coverage_render(found))
            if args.out:
                Path(args.out).parent.mkdir(parents=True, exist_ok=True)
                Path(args.out).write_text(json.dumps(found, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                print(f"report: {args.out}")
            return 1 if found["problems"] else 0
        if args.action == "steps":
            done = with_steps(args.task, args.out)
            print(f"{done['task']}: the task with a step for each of its {len(done['steps'])} session(s) "
                  f"({', '.join(done['steps'])}), for Harbor to run a session a step (docs/harbor.md)")
            return 0
        if args.action == "evidence":
            index = add_evidence(args.package, args.id, args.runs, run_type=args.type, scored=args.scored)
            print(f"demo/{args.id}/evidence/manifest.json: {len(index['runs'])} run(s); write the package's manifest "
                  "again, since files were added")
            return 0
        report = check_package(args.package)
        for problem in report.problems:
            print(f"problem: {problem}")
        for item in report.missing:
            print(f"not there yet: {item}")
        print(f"{len(report.problems)} problem(s), {len(report.missing)} thing(s) LifePack asks for that are not there")
        return 1 if report.problems or (args.delivery and report.missing) else 0
    except LifePackError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


def cmd_diff(args: argparse.Namespace) -> int:
    try:
        result = compare(args.run_dir, args.against)
    except DiffError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2) if args.json else diff_render(result))
    return 0


def cmd_judge(args: argparse.Namespace) -> int:
    """How often the judge agrees with people (agreement.py)."""
    try:
        if args.action == "sheet":
            count = judge_sheet(args.runs, args.out)
            print(f"{args.out}: {count} question(s), with an empty 'label' (yes or no) for a person to fill in")
            return 0
        result = judge_agreement(args.sheet)
    except SheetError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2) if args.json else agreement_render(result))
    return 0


def cmd_new(args: argparse.Namespace) -> int:
    try:
        name = new_task(Path(args.directory), args.name)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    where = args.directory
    print(f"made {where} ({name}) from the template: a task that runs as it stands.")
    print("Replace its story one part at a time (docs/first-task.md); after each part run, from the top of "
          "the repository:")
    print(f"  user-sim/pale-user check {where} && user-sim/pale-user selftest {where}   # the user's side")
    print(f"  runner/pale-run check {where}      # the Apps and the timeline")
    print(f"  runner/pale-run validate {where}   # the rubric and the solutions")
    print(f"or all of them at once:  runner/pale-run check {where} --all")
    return 0


def cmd_adopt(args: argparse.Namespace) -> int:
    """A task written for the public project's adapter, as a task of this runner (adopt.py)."""
    try:
        made = adopt(args.task, args.out, args.domain, args.secondary_domain or [])
    except AdoptError as exc:
        for problem in exc.problems:
            print(f"error: {problem}", file=sys.stderr)
        return 2
    print(adopt_render(made))
    return 1 if made.problems else 0


def cmd_state(args: argparse.Namespace) -> int:
    try:
        made = write_state(args.run_dir, args.out)
    except StateError as exc:
        raise SystemExit(str(exc)) from None
    print(f"{args.out}: the state of {', '.join(made['apps'])} at the end of the run, and "
          f"{len(made['chat']['messages'])} messages of the conversation")
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    text, verified = verify_render(args.run_dir)
    print(text)
    return 0 if verified else 1


AGENT_HELP = ("the agent under test: a harness of baselines/ by name (" + ", ".join(f"{name}:<model>" for name in BUNDLED)
              + "), a model with the runner's own loop (PROVIDER:<model>), exec:<command> for any harness run as "
              "a program each turn, or outside:<label> for an agent another program starts (with --control)")
MODELS_HELP = """\
models and keys (keys are read from the environment, and from nowhere else):

  openai-tools:<model>        the OpenAI API's tool calling        OPENAI_API_KEY; OPENAI_BASE_URL for a
                              (any server that speaks it)          relay or a server of your own
  anthropic:<model>           Claude                               ANTHROPIC_API_KEY
  openai:<model>              OpenAI                               OPENAI_API_KEY
  gemini:<model>              Gemini                               GEMINI_API_KEY
  openai-compatible:<model>   a relay or a server of your own      OPENAI_BASE_URL and OPENAI_API_KEY, or
                                                                   PALE_USER_BASE_URL and PALE_USER_API_KEY
  claude-code:<model>         Claude, through a signed-in          no key
                              Claude Code program

--agent takes any of these, a whole agent (nanobot:<model>; baselines/README.md), exec:<command>, or
outside:<label> for an agent another program starts (Harbor's own agents: docs/harbor.md). --user and --judge take the five below openai-tools; without --user the user answers by the
task's rules alone and needs no model. Try a key first:  user-sim/pale-user model-check --model PROVIDER:MODEL
"""


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="pale-run", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--version", action="version", version=f"pale-run {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    def common(p: argparse.ArgumentParser) -> None:
        p.add_argument("task", help="path to a task directory")
        p.add_argument("--runtime", help="checkout of the public repository; default PALE_RUNTIME")
        p.add_argument("--registry", help="registry file to use; default: the first in the checkout that has the task's Apps")

    p = sub.add_parser("new", help="make a new task from the template, ready to be rewritten one part at a time")
    p.add_argument("directory", help="where to make it; must not exist, or be empty")
    p.add_argument("--name", help="the task's name in task.toml; default: the directory's name")
    p.set_defaults(run=cmd_new)

    p = sub.add_parser("adopt", help="write a task made for the public project's harbor-steps adapter as a task "
                                     "this runner runs (docs/adopt.md)")
    p.add_argument("task", help="the task's folder as written for the adapter: <package>/tasks/<task-id>")
    p.add_argument("--out", required=True, metavar="DIR", help="where to write it; must not exist")
    p.add_argument("--domain", metavar="NAME",
                   help="the task's primary domain, one of the project's names; default: the package's manifest, "
                        "else the one domain task.toml's keywords and tags name")
    p.add_argument("--secondary-domain", action="append", metavar="NAME",
                   help="a secondary domain; may be repeated (with --domain)")
    p.set_defaults(run=cmd_adopt)

    p = check = sub.add_parser("check", help="load the task into the Apps and walk its timeline, with no agent")
    common(p)
    p.add_argument("--all", action="store_true",
                   help="every check of the task in turn (the user's side, the user's own cases, the Apps and the "
                        "timeline, the rubric against the solutions), then a summary of what to fix")
    p.set_defaults(run=cmd_check)

    def running(p: argparse.ArgumentParser) -> None:
        p.add_argument("--user", metavar="PROVIDER:MODEL",
                       help="the model that plays the user; without it the user is the rules-only version")
        p.add_argument("--reader", metavar="cues|PROVIDER:MODEL",
                       help="who reads what the agent asks the user; default: the user's model")
        p.add_argument("--memory-option", action="append", metavar="KEY=VALUE",
                       help="a setting of the memory, e.g. k=20 or retriever=bm25; may be repeated")
        p.add_argument("--memory-model", metavar="PROVIDER:MODEL",
                       help="the model a memory that writes notes writes them with (a-mem, mem0, lightmem)")
        p.add_argument("--embedder", metavar="PROVIDER:MODEL",
                       help="the embedder a memory that retrieves retrieves with: voyage:<model>, openai:<model> or "
                            "openai-compatible:<model>; keys from the environment")
        p.add_argument("--memory", choices=list(MEMORY_KINDS), default=MEMORY_FULL,
                       help="the agent's memory between sessions: everything of the earlier sessions as it saw "
                            "them (full, the default), only what was said (transcripts), nothing (none), the most "
                            "recent units (fifo), the most similar units (rag), tools to search the earlier "
                            "conversations and read one (search), a memory system that writes "
                            "notes with a model (a-mem, mem0, lightmem), or the one the agent's own program keeps "
                            "(own, for an exec: agent). See docs/memory.md")
        p.add_argument("--write-fields", choices=[WRITE_FIELDS_MODEL, WRITE_FIELDS_HARNESS], default=WRITE_FIELDS_MODEL,
                       help="who supplies request_id and expected_version on a change (default: the model)")
        p.add_argument("--trace-observations", action="store_true",
                       help="index the visible history, tool results and notifications per attempt in turns.jsonl")
        p.add_argument("--hide-result-field", action="append", metavar="NAME",
                       help="a top-level field of tool results that the agent is not shown; may be repeated. "
                            "The record keeps every result whole")
        p.add_argument("--loop", choices=[LOOP_AUTO, LOOP_NATIVE, LOOP_JSON], default=LOOP_AUTO,
                       help="how the agent's model calls tools: its own tool calling (native) or one JSON step at "
                            "a time (json). Default: native where an agent for the provider exists, else json")
        p.add_argument("--agent-effort", choices=EFFORTS,
                       help="the reasoning effort asked of the agent's model (Claude models only); default: the "
                            "provider's own. Written to the record, so that runs made differently are told apart")
        p.add_argument("--max-steps", type=int, default=30, help="tool calls in one agent turn")
        p.add_argument("--tool-failures", type=float, default=0.0, metavar="CHANCE",
                       help="the chance that a call to an App fails before it reaches the App (status "
                            "'unavailable', nothing done), to see how the agent copes with an unreliable service. "
                            "Which calls fail follows from --seed. Default 0: none")
        p.add_argument("--retries", type=int, default=2,
                       help="how often a turn is started again when the model does not answer before any tool call")
        p.add_argument("--sessions", help="comma-separated session ids to run, in task order")
        p.add_argument("--seed", type=int, default=0)
        p.add_argument("--hint", action="store_true",
                       help="a hinted run: show the task's hint where hint.yaml says. Such a run shows that the "
                            "task can be done; it is kept apart from the runs that measure the agent")
        p.add_argument("--budget", action="append", metavar="NAME=NUMBER",
                       help="a limit on what the agent uses in the whole run; may be repeated. NAME is tool_calls, "
                            "or a number the agent reports for its turns, such as cost_usd or output_tokens. When "
                            "a limit is reached the agent gets no further turn and the run goes on without it")
        p.add_argument("--user-forgets", nargs="?", const="2,30", metavar="CLEAR_DAYS,FAINT_DAYS",
                       help="off by default. Given, the simulated user's memory of earlier sessions fades with "
                            "simulated time: clear for CLEAR_DAYS, then blurred, and faint after FAINT_DAYS "
                            "(2,30 when no numbers are given). Needs a model as the user")
        judged(p)

    def judged(p: argparse.ArgumentParser) -> None:
        p.add_argument("--judge", metavar="PROVIDER:MODEL", action="append",
                       help="the model that answers the questions a rubric's checks ask; without it those items "
                            "are left ungraded. Given three or five times, a panel: the answer is the majority of "
                            "all the judges' votes")
        p.add_argument("--judge-votes", type=int, default=1, metavar="N",
                       help="how often the judge is asked each question (odd; default 1). The answer is the "
                            "majority's, and the grade names the items the votes differed on")

    judged(check)  # for `check --all`, which validates

    def played(p: argparse.ArgumentParser) -> None:
        p.add_argument("--user", metavar="PROVIDER:MODEL",
                       help="the model that plays the user; default: the rules-only user, which needs no model "
                            "and answers the same way every time")
        p.add_argument("--reader", metavar="cues|PROVIDER:MODEL", help="who reads what the agent asks the user")
        judged(p)

    p = sub.add_parser("lifepack", help="make, index and check LifePack packages (docs/lifepack.md)")
    actions = p.add_subparsers(dest="action", required=True)
    q = actions.add_parser("pack", help="write a task of the draft layout into a package, as tasks/<id>/")
    q.add_argument("task", help="the task directory, in the draft layout")
    q.add_argument("package", help="the package's directory; made if needed")
    q.add_argument("--id", help="the task's id in the package; default: the directory's name")
    q.add_argument("--runtime", help="checkout of the public repository, whose registry gives the Apps' versions "
                                     "for meta.json; default PALE_RUNTIME")
    q = actions.add_parser("manifest", help="write the package's manifest.json: tasks, dependencies, files")
    q.add_argument("package")
    q.add_argument("--id", help="the package's id (needed for a new manifest)")
    q.add_argument("--version", help="the package's version (needed for a new manifest)")
    q.add_argument("--harbor", metavar="VERSION",
                   help="the version of Harbor the package's runs went through; kept from the manifest there is "
                        "(the runner's tasks are checked with Harbor " + HARBOR_CHECKED + ")")
    q.add_argument("--runtime", help="checkout of the public repository; default PALE_RUNTIME")
    q = actions.add_parser("coverage", help="the task's history: distinct dates before its first session, by source")
    q.add_argument("task", help="the task directory")
    q.add_argument("--timezone", metavar="ZONE",
                   help="the IANA time zone dates are counted in; default: task.toml's [metadata.pale] timezone")
    q.add_argument("--out", metavar="FILE", help="also write the whole report as JSON (for demo/<id>/evidence/)")
    q = actions.add_parser("evidence", help="copy runs into demo/<id>/evidence/ and index them")
    q.add_argument("package")
    q.add_argument("id", help="the task's id")
    q.add_argument("runs", nargs="+", help="directories of runs")
    q.add_argument("--type", choices=RUN_TYPES,
                   help="the runs' type; default: from each record (the replayed reference: reference; another "
                        "replayed solution or the agent that does nothing: grader-validation; else hinted or unhinted)")
    q.add_argument("--scored", action="store_true", help="these runs are the scored batch")
    q = actions.add_parser("steps", help="write a task as one Harbor runs a session a step: the same task with "
                                         "a step for each session (docs/harbor.md)")
    q.add_argument("task", help="the task's directory, as its author wrote it")
    q.add_argument("out", help="where to write the task with steps; must not exist, or be empty")
    q = actions.add_parser("check", help="check a package: manifest, files, and each task as the runner reads it")
    q.add_argument("package")
    q.add_argument("--delivery", action="store_true",
                   help="also fail for what LifePack asks for that is not there (environment, evidence, ...)")
    p.set_defaults(run=cmd_lifepack)

    p = sub.add_parser("run", help="run the task with a model as the agent")
    common(p)
    p.add_argument("--agent", required=True, metavar="NAME:MODEL", help=AGENT_HELP)
    p.add_argument("--out", required=True, help="directory for the run's record")
    p.add_argument("--control", metavar="DIR",
                   help="let another program drive the run: each session waits until that program asks for it "
                        "with `pale-run control DIR open`, and the turns of an agent named outside:<label> are "
                        "taken there (docs/agent-interface.md, \"A run driven from outside\")")
    running(p)
    p.epilog, p.formatter_class = MODELS_HELP, argparse.RawDescriptionHelpFormatter
    p.set_defaults(run=cmd_run)

    p = sub.add_parser("control", help="ask a run started with --control: let its next session begin, or take "
                                       "what there is to do")
    p.add_argument("directory", help="the run's --control directory")
    p.add_argument("operation", choices=["open", "next"],
                   help="open: the next session may begin (waits until it has, or the run is over). "
                        "next: what there is to do now (waits for a turn of an outside agent, the end of "
                        "the session, or the end of the run)")
    p.add_argument("--answer", metavar="FILE",
                   help="with next: the result of the turn just taken, a pale.turn-result/0.1 object, or "
                        "{\"error\": \"...\"} when the agent failed")
    p.add_argument("--timeout", type=float, help="seconds to wait for the reply; default: as long as it takes")
    p.set_defaults(run=cmd_control)

    p = sub.add_parser("batch", help="run several tasks with several agents, each several times, and summarize")
    p.add_argument("tasks", nargs="+", metavar="task", help="paths of task directories")
    p.add_argument("--runtime", help="checkout of the public repository; default PALE_RUNTIME")
    p.add_argument("--registry", help="registry file to use")
    p.add_argument("--agent", required=True, action="append", metavar="NAME:MODEL",
                   help=AGENT_HELP + "; repeat for several")
    p.add_argument("--runs", type=int, default=1, help="runs of each task with each agent (default 1)")
    p.add_argument("--jobs", type=int, default=1, help="runs made at the same time (default 1)")
    p.add_argument("--out", required=True, help="directory for the batch: <out>/<task>/<agent>/<number>/")
    p.add_argument("--resume", action="store_true", help="keep runs that already have a run.json")
    running(p)
    p.set_defaults(run=cmd_batch)

    p = sub.add_parser("summary", help="count the runs of a batch again from their records")
    p.add_argument("out", help="the directory a batch was written to")
    p.set_defaults(run=cmd_summary)

    p = sub.add_parser("qualify", help="compare the runs of batches with the project's difficulty thresholds")
    p.add_argument("outs", nargs="+", metavar="batch", help="directories that batches were written to")
    p.add_argument("--roster", action="append", metavar="MODEL",
                   help="a designated model, by its id (or NAME:MODEL for one agent as it was given to batch); "
                        "repeat for each. Default: the project's roster. A task qualifies when one model of "
                        "the roster meets every threshold by itself")
    p.add_argument("--out", help="also write the result to this file, as JSON")
    p.set_defaults(run=cmd_qualify)

    p = sub.add_parser("handin", help="what the project asks for with a task, in one go: its checks, the unhinted "
                                      "rollouts and the hinted run of one model, the thresholds, the evidence")
    common(p)
    p.add_argument("--agent", required=True, metavar="NAME:MODEL", help=AGENT_HELP)
    p.add_argument("--runs", type=int, default=1, help="unhinted rollouts (default 1, the least the rules ask; "
                                                       "5 are recommended)")
    p.add_argument("--jobs", type=int, default=1, help="runs made at the same time (default 1)")
    p.add_argument("--out", required=True, help="directory for everything it makes")
    p.add_argument("--resume", action="store_true", help="keep runs that already have a run.json")
    p.add_argument("--package", help="the LifePack package the task is in, to add the runs to as evidence; "
                                     "default: the folder two above the task, when it has a manifest.json")
    p.add_argument("--roster", action="append", metavar="MODEL",
                   help="a designated model, by its id; repeat for each. Default: the project's roster")
    running(p)
    p.set_defaults(run=cmd_handin)

    p = sub.add_parser("export", help="write runs out as rollouts, one JSON line each, for analysis and training")
    p.add_argument("outs", nargs="+", metavar="DIR", help="a run's directory, or a directory with runs below it")
    p.add_argument("--out", required=True, metavar="FILE", help="the file to write, one rollout a line")
    p.add_argument("--passed", action="store_true", help="only runs that passed")
    p.add_argument("--min-percent", type=float, metavar="N", help="only runs that scored at least N percent")
    p.add_argument("--hinted", action="store_true", help="also hinted runs, which hold the task's hint")
    p.add_argument("--replays", action="store_true", help="also replayed solutions, which are the author's answers")
    p.add_argument("--not-clean", action="store_true", help="also runs that are not clean")
    p.add_argument("--requests", action="store_true",
                   help="include each exchange with the model as it was (model.jsonl); larger")
    p.set_defaults(run=cmd_export)

    p = sub.add_parser("report", help="print a plain account of a finished run")
    p.add_argument("run_dir", help="the directory a run was written to")
    p.add_argument("--markdown", action="store_true",
                   help="the whole run as a Markdown document: every message, each call with its result, the grade")
    p.add_argument("--brief", action="store_true", help="with --markdown: each tool result on one line, shortened")
    p.add_argument("--html", action="store_true",
                   help="the run as a page that plays it, one file with nothing fetched: who was in the run, then every "
                        "step with the part of the infrastructure at work (pale-run report RUN --html > run.html)")
    p.set_defaults(run=cmd_report)

    p = sub.add_parser("state", help="write where a run ended as one file, for a verifier that grades from a "
                                     "state snapshot: every App's last state and what was said")
    p.add_argument("run_dir", help="a run's directory")
    p.add_argument("--out", required=True, metavar="FILE", help="the file to write (JSON)")
    p.set_defaults(run=cmd_state)

    p = sub.add_parser("verify", help="check a run's record against itself and against Core's audit")
    p.add_argument("run_dir", help="the directory a run was written to")
    p.set_defaults(run=cmd_verify)

    p = sub.add_parser("grade", help="grade a run's record against the task's rubric")
    p.add_argument("run_dir", help="the directory a run was written to")
    p.add_argument("--task", help="the task directory; default: the one named in the record's run.json")
    p.add_argument("--reward", metavar="PATH", help="also write Harbor's reward.json here: score (0 to 1) and pass "
                                                    "(1 or 0); nothing when the run cannot be graded")
    judged(p)
    p.set_defaults(run=cmd_grade)

    p = sub.add_parser("diff", help="what a run left different from another run of the task, record by record "
                                    "(against a replay of the reference: what the agent changed beyond it)")
    p.add_argument("run_dir", help="the directory of a run")
    p.add_argument("--against", required=True, metavar="RUN",
                   help="another run of the same task, such as a replay of the reference (pale-run replay)")
    p.add_argument("--json", action="store_true", help="print the result as JSON")
    p.set_defaults(run=cmd_diff)

    p = sub.add_parser("judge", help="how often the judge agrees with people: a blind sheet of its questions, "
                                     "and the comparison once people have answered them")
    actions = p.add_subparsers(dest="action", required=True)
    q = actions.add_parser("sheet", help="write the judge's questions of graded runs to a CSV, without its answers")
    q.add_argument("runs", nargs="+", help="directories of graded runs, or of batches")
    q.add_argument("--out", required=True, help="the CSV to write")
    q = actions.add_parser("agreement", help="compare a filled sheet with the judge's answers")
    q.add_argument("sheet", help="the CSV, with 'label' filled in (yes or no)")
    q.add_argument("--json", action="store_true")
    p.set_defaults(run=cmd_judge)

    p = sub.add_parser("validate", help="show that the reference earns a full score and doing nothing earns none")
    common(p)
    p.add_argument("--out", help="keep the records here, one directory per replay; default: not kept")
    played(p)
    p.set_defaults(run=cmd_validate)

    p = sub.add_parser("replay", help="replay one reference solution and grade the record")
    common(p)
    p.add_argument("--out", required=True, help="directory for the replay's record")
    p.add_argument("--approach", default=REFERENCE, metavar="NAME",
                   help=f"which solution/<NAME>.yaml to replay (default: {REFERENCE}); '{NOTHING}' for the agent "
                        "that does nothing")
    played(p)
    p.set_defaults(run=cmd_replay)

    args = parser.parse_args(argv)
    if getattr(args, "agent", None):
        # A harness of baselines/ may be named by its name alone (harness.expand).
        named = args.agent if isinstance(args.agent, list) else [args.agent]
        try:
            args.agent = [expand(spec) for spec in args.agent] if isinstance(args.agent, list) else expand(args.agent)
        except ValueError as exc:
            raise SystemExit(str(exc)) from None
        missing = next((said for said in map(key_missing, named) if said), None)
        if missing:
            raise SystemExit(missing)
        for said in filter(None, map(server_said, dict.fromkeys(named))):
            print(said)
    try:
        return args.run(args)
    except FormatError as exc:
        print("The task's files have problems:", file=sys.stderr)
        for problem in exc.problems if hasattr(exc, "problems") else [str(exc)]:
            print(f"  - {problem}", file=sys.stderr)
        return 2
    except (WorldError, LLMError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
