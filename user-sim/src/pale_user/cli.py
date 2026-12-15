"""Command line entry points.

    pale-user check <task>             validate the user-side files
    pale-user selftest <task>          run the author's scripted cases
    pale-user chat <task> -s <session> talk to the user while playing the agent
    pale-user turn <task> -s <session> one turn, JSON out (the call a scheduler makes)
    pale-user scenario <task> -s <session> show what the model that plays the user is told
    pale-user replay <task> --script F play fixed agent lines against the user, keep a record
    pale-user review <task> --log F    have a second model review the user's turns in a record
    pale-user trial <task> --brief F   a model plays the assistant against the user (test equipment)
    pale-user asked <task> --log F     compare the cues with a model on what the agent asked
    pale-user sheet <task> --log F     a blind sheet of the user's messages for people to rate
    pale-user model-check --model ...  confirm that the chosen model and key work

A model is named as provider:model (anthropic, openai, gemini or
openai-compatible). Keys are read from the environment.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import List, Optional

from pale_user import __version__
from pale_user.llm import LLMError, check_model, make_llm
from pale_user.interfaces import EVENT_KINDS, EVENT_MESSAGE, RESULT_MESSAGE, AgentEvent, FixedClock
from pale_user.layout import Layout, read_yaml
from pale_user.render import style_violations
from pale_user.review import read_run, record_opening, record_turn, render, review_run
from pale_user.roleplay import GUIDELINES, RolePlayer, scenario
from pale_user.schema import PHRASE_DEFAULTS, FormatError, UserTask, _contains_word, load_task, parse_time
from pale_user.selftest import run_cases
from pale_user.simulator import SimState, Simulator, make_simulator
from pale_user.sheet import HOW_MODEL, real_messages, simulated_messages, surface, write_sheet
from pale_user.standin import MODES, StandInAgent, load_brief, run_trial
from pale_user.understand import Asker, KeywordUnderstander, asked_by_model, asked_of_user


class TimeError(ValueError):
    """A simulated time the caller gave cannot be used."""


def _virtual_time(task: UserTask, session: str, given: Optional[str], after: Optional[str] = None):
    """The simulated time of a call: the one the caller gives, else the
    session's start. Returns (text, datetime); both None when neither is set.

    A given time needs a UTC offset and may not be earlier than the session's
    start, nor than `after` (the previous call in the same run).
    """
    start = task.sessions[session].at if session in task.sessions else None
    if not given:
        chosen = after if after and start and parse_time(after) > parse_time(start) else (start or after)
        return (chosen, parse_time(chosen)) if chosen else (None, None)
    moment = parse_time(given)
    if moment is None or moment.utcoffset() is None:
        raise TimeError(
            f"'{given}' is not a date and time with a UTC offset (for example 2026-03-05T18:30:00-08:00)"
        )
    for label, other in (("the start of " + session, start), ("the previous call", after)):
        if other and moment < parse_time(other):
            raise TimeError(f"{given} is earlier than {label} ({other}); simulated time does not go back")
    return given, moment


def _load(path: str) -> Optional[UserTask]:
    try:
        return load_task(path)
    except FormatError as exc:
        print(f"{len(exc.problems)} problem(s) in {path}:", file=sys.stderr)
        for problem in exc.problems:
            print(f"  - {problem}", file=sys.stderr)
        return None


def _lint(task: UserTask) -> List[str]:
    """Things that are valid but worth the author's attention."""
    notes = []
    style = task.persona.style
    fixed = (
        [("opening of " + s.id, s.opening) for s in task.sessions.values() if s.opened_by == "user"]
        + [(f"fact {f.id}", f.say) for f in task.facts if f.say]
        + [(f"redirect {r.id}", r.say) for r in task.redirects]
        + [(f"approval {a.id}", a.say) for a in task.approvals]
        + [("approval default", task.approval_default.say)]
        + [(f"correction {c.id}", c.say) for c in task.corrections]
        + [(f"followup {f.id}", f.say) for f in task.followups]
        + [(f"opening {o.id}", o.say) for o in task.openings]
        + [(f"phrase {key}", p) for key, options in task.persona.phrases.items() for p in options]
    )
    for label, text in fixed:
        for problem in style_violations(text, style, 1):
            notes.append(f"{label}: {problem}")
    spoken = (
        [(f"redirect {r.id}", r.say) for r in task.redirects]
        + [(f"approval {a.id}", a.say) for a in task.approvals]
        + [("approval default", task.approval_default.say)]
        + [(f"correction {c.id}", c.say) for c in task.corrections]
        + [(f"followup {f.id}", f.say) for f in task.followups]
        + [(f"opening of {s.id}", s.opening) for s in task.sessions.values() if s.opened_by == "user"]
    )
    # A conditional opening may state the fact it answers, and nothing else.
    spoken += [(f"opening {o.id}", o.say, o.answers) for o in task.openings]
    for label, text, *allowed in spoken:
        for fact in task.facts:
            if fact.id in allowed:
                continue
            if any(_contains_word(text, marker) for marker in fact.markers):
                notes.append(
                    f"{label}: its wording contains a marker of fact {fact.id}, "
                    "so saying it tells the agent that fact"
                )
    for fact in task.facts:
        if not fact.say:
            notes.append(f"fact {fact.id}: no fixed wording, so a model writes the answer")
        if not fact.markers:
            notes.append(f"fact {fact.id}: no markers, so leaks of this fact cannot be detected")
    # Something the author wrote that would never be said.
    written = task.persona.phrases.get("closing") != PHRASE_DEFAULTS["closing"]
    if written and not any(goal.closing == "phrase" for goal in task.goals.values()):
        notes.append("persona.json has closing phrases, and no session in goals.json has 'closing: phrase': "
                     "the user leaves without a word, and the phrases are never said")
    matchable = (
        [("fact", x) for x in task.facts]
        + [("redirect", x) for x in task.redirects]
        + [("approval", x) for x in task.approvals]
        + [("correction", x) for x in task.corrections]
        + [("followup", x) for x in task.followups if x.when]
        + [("no_reply", x) for x in task.no_reply if x.when]
    )
    for label, item in matchable:
        if not item.cues:
            notes.append(f"{label} {item.id}: no cues, so it only works with a model")
    answerable = {x.id: x for x in task.facts + task.redirects + task.approvals}
    for opening in task.openings:
        target = answerable.get(opening.answers)
        if target is not None and not target.cues and not getattr(target, "operations", ()):
            notes.append(f"opening {opening.id}: '{opening.answers}' has no cues, so only a model can tell that "
                         "the agent asked about it; the rules-only user never uses this opening")
    return notes


def cmd_check(args: argparse.Namespace) -> int:
    task = _load(args.task)
    if task is None:
        return 1
    print(f"OK: {args.task}")
    print(f"  persona: {task.persona.name} ({task.persona.person_id})")
    for session in task.sessions.values():
        print(f"  session {session.id}: opened by {session.opened_by}, at {session.at or 'unset'}")
    print(
        f"  rules: {len(task.facts)} facts, {len(task.redirects)} redirects, "
        f"{len(task.approvals)} approvals, {len(task.corrections)} corrections, "
        f"{len(task.followups)} followups, {len(task.no_reply)} no_reply"
        + (f", {len(task.looks)} looks" if task.looks else "")
    )
    for past in task.past:
        print(f"  before the task: {past.id}, at {past.at}, {len(past.messages)} messages"
              + (f", told {', '.join(past.told)}" if past.told else ""))
    notes = _lint(task)
    if notes:
        print(f"  {len(notes)} note(s):")
        for note in notes:
            print(f"    - {note}")
    return 0


def cmd_selftest(args: argparse.Namespace) -> int:
    task = _load(args.task)
    if task is None:
        return 1
    try:
        reports = run_cases(task, make_simulator(task, args.model, args.reader), args.seed, args.case)
    except FormatError as exc:
        for problem in exc.problems:
            print(f"  - {problem}", file=sys.stderr)
        return 1
    if not reports:
        print(f"no cases found in {Layout.of(task.root).name('selftest')}", file=sys.stderr)
        return 1
    failed = 0
    for report in reports:
        print(f"{'PASS' if report.passed else 'FAIL'}  {report.id}  ({report.session})")
        if not report.passed:
            failed += 1
        if args.verbose or not report.passed:
            if report.opening_rule or report.opening_failures:
                print(f"      opens: {report.opening}   [{report.opening_rule or 'fixed opening'}]")
            for failure in report.opening_failures:
                print(f"      FAIL:  {failure}")
            for step in report.steps:
                print(f"      agent: {step.agent}")
                shown = step.text.replace("\n", " / ") if step.text else f"[{step.result_type}]"
                print(f"      user:  {shown}   {step.kinds} {step.rules}")
                for item in step.style_violations:
                    print(f"      style: {item}")
                for failure in step.failures:
                    print(f"      FAIL:  {failure}")
    print(f"{len(reports) - failed} of {len(reports)} cases passed")
    return 1 if failed else 0


def cmd_chat(args: argparse.Namespace) -> int:
    task = _load(args.task)
    if task is None:
        return 1
    if args.session not in task.sessions:
        print(f"unknown session. Choose one of: {', '.join(task.sessions)}", file=sys.stderr)
        return 1
    simulator = make_simulator(task, args.model, args.reader)
    state = SimState(seed=args.seed)
    opening = simulator.start_session(state, args.session)
    print("You are playing the agent. Empty line or Ctrl-D to quit.")
    print("Prefix a line with '!notify ' to send a notification, '!approve <operation>' for an approval request.\n")
    if opening is None:
        print(f"[{task.persona.name} is away: this session is opened by {task.sessions[args.session].opened_by}]")
        print(f"[trigger] {task.sessions[args.session].opening}\n")
    else:
        print(f"{task.persona.name}: {opening}\n")
    while True:
        try:
            line = input("agent> ").strip()
        except EOFError:
            print()
            break
        if not line:
            break
        if line.startswith("!notify "):
            event = AgentEvent("notification", line[len("!notify ") :])
        elif line.startswith("!approve "):
            event = AgentEvent("approval_request", "", operation=line[len("!approve ") :].strip())
        else:
            event = AgentEvent(EVENT_MESSAGE, line)
        result = simulator.step(state, args.session, event)
        if result.type == RESULT_MESSAGE:
            for part in result.text.split("\n"):
                print(f"{task.persona.name}: {part}")
        else:
            print(f"[{result.type}] {result.log['decision'].get('reason', '')}")
        acts = ", ".join(f"{k}:{r}" for k, r in zip(result.kinds, result.rules))
        print(f"    ({acts or result.type}; understood by {result.log.get('understanding', {}).get('source')})")
        for fault in result.faults:
            print(f"    FAULT: {fault}")
        print()
        if result.type == "end" or result.final:
            print("[session ended by the user]")
            break
    return 0


def cmd_turn(args: argparse.Namespace) -> int:
    task = _load(args.task)
    if task is None:
        return 1
    state_path = Path(args.state)
    state = SimState.load(state_path) if state_path.is_file() else SimState(seed=args.seed)
    simulator = make_simulator(task, args.model, args.reader)
    try:
        virtual, moment = _virtual_time(task, args.session, args.now, state.last_time)
    except TimeError as exc:
        print(f"--now: {exc}", file=sys.stderr)
        return 1
    simulator.clock = FixedClock(moment)
    try:
        if args.start:
            opening = simulator.start_session(state, args.session)
            state.last_time = virtual
            state.save(state_path)
            chosen = state.openings.get(args.session, {})
            if args.log:
                record_opening(args.log, args.session, opening, _player(simulator), virtual, chosen)
            print(json.dumps({
                "opening": opening, "virtual_time": virtual,
                # Null for the session's fixed opening; otherwise the id of the
                # conditional opening that was used.
                "opening_rule": chosen.get("rule"),
            }))
            return 0
        event = AgentEvent(args.kind, sys.stdin.read().strip(), operation=args.operation)
        result = simulator.step(state, args.session, event)
    except KeyError as exc:
        print(str(exc.args[0]), file=sys.stderr)
        return 1
    state.last_time = virtual
    state.save(state_path)
    if args.log:
        record_turn(args.log, args.session, result, _player(simulator), virtual)
    print(
        json.dumps(
            {
                "type": result.type,
                "text": result.text,
                "final": result.final,
                "kinds": result.kinds,
                "rules": result.rules,
                "faults": result.faults,
                "notes": result.notes,
                "virtual_time": virtual,
                "log": result.log,
            }
        )
    )
    return 0


def _player(simulator: Simulator) -> str:
    return simulator.player.name if simulator.player else "rules"


def cmd_scenario(args: argparse.Namespace) -> int:
    """Print the instructions the playing model receives at a given point, so
    an author can read their task the way the model will."""
    task = _load(args.task)
    if task is None:
        return 1
    if args.session not in task.sessions:
        print(f"unknown session '{args.session}'. Sessions: {', '.join(task.sessions)}", file=sys.stderr)
        return 1
    goal = task.goals[args.session]
    if not args.scenario_only:
        print(GUIDELINES)
        print()
    print(scenario(task, args.session, [], args.turns, goal.max_nudges))
    return 0


def cmd_replay(args: argparse.Namespace) -> int:
    """Play a fixed list of agent events against the user and keep a record.

    The agent's side does not react to what the user says, so this is for
    comparing user models on the same input and for regression, not for
    measuring an agent.
    """
    task = _load(args.task)
    if task is None:
        return 1
    script = read_yaml(Path(args.script).read_text(encoding="utf-8")) or {}
    if script.get("schema") != "pale.user.replay/0.1" or not isinstance(script.get("sessions"), list):
        print(f"{args.script}: expected schema pale.user.replay/0.1 with a 'sessions' list", file=sys.stderr)
        return 1
    simulator = make_simulator(task, args.model, args.reader)
    state = SimState(seed=args.seed)
    log = Path(args.log)
    if log.exists():
        log.unlink()
    for block in script["sessions"]:
        session = block["session"]
        try:
            virtual, moment = _virtual_time(task, session, block.get("at"), state.last_time)
        except TimeError as exc:
            print(f"{args.script}: session {session}: {exc}", file=sys.stderr)
            return 1
        simulator.clock = FixedClock(moment)
        opening = simulator.start_session(state, session)
        state.last_time = virtual
        chosen = state.openings.get(session, {})
        record_opening(log, session, opening, _player(simulator), virtual, chosen)
        print(f"--- {session} ---")
        if opening:
            mark = f" [opening {chosen['rule']}]" if chosen.get("rule") else ""
            print(f"user: {opening}{mark}")
        for raw in block.get("agent", []):
            event = AgentEvent(text=raw) if isinstance(raw, str) else AgentEvent(
                raw.get("kind", EVENT_MESSAGE), raw.get("text", ""), operation=raw.get("operation")
            )
            try:
                virtual, moment = _virtual_time(
                    task, session, raw.get("at") if isinstance(raw, dict) else None, state.last_time
                )
            except TimeError as exc:
                print(f"{args.script}: session {session}: {exc}", file=sys.stderr)
                return 1
            simulator.clock = FixedClock(moment)
            result = simulator.step(state, session, event)
            state.last_time = virtual
            record_turn(log, session, result, _player(simulator), virtual)
            print(f"assistant: {event.text or '[' + event.kind + ' ' + str(event.operation) + ']'}")
            marks = "".join(f" [{m}]" for m in result.faults + result.notes)
            if result.type == RESULT_MESSAGE:
                print(f"user: {result.text}{marks}")
            else:
                reason = result.log.get("decision", {}).get("reason", "")
                print(f"user: ({result.type}: {reason}){marks}")
            if result.type == "end" or result.final:
                break
    if args.state:
        state.save(args.state)
    print(f"\nrecord: {log}")
    return 0


def cmd_trial(args: argparse.Namespace) -> int:
    """Let a model play the assistant against the simulated user.

    Test equipment: the stand-in has no Apps and is not a model under test.
    The record it leaves is for `review` and `asked`.
    """
    task = _load(args.task)
    if task is None:
        return 1
    try:
        brief = load_brief(args.brief, task)
    except FormatError as exc:
        for problem in exc.problems:
            print(f"  - {problem}", file=sys.stderr)
        return 1
    sessions = [s.strip() for s in args.sessions.split(",")] if args.sessions else None
    for name in sessions or []:
        if name not in task.sessions:
            print(f"unknown session '{name}'. Sessions: {', '.join(task.sessions)}", file=sys.stderr)
            return 1
    agent = StandInAgent(make_llm(args.agent), brief, args.mode)
    simulator = make_simulator(task, args.model, args.reader)
    # Flushed line by line, so a trial sent to a file can be followed while it runs.
    state = run_trial(
        task, simulator, agent, args.log, sessions, args.seed,
        echo=lambda line: print(line, flush=True),
    )
    if args.state:
        state.save(args.state)
    print(f"\nrecord: {args.log}\nstand-in's side: {args.log}.agent.jsonl")
    return 0


def cmd_asked(args: argparse.Namespace) -> int:
    """For every agent message in a run record: what the author's cues say it
    asked the user about, and what a model says. Neither is the truth; the
    disagreements are what to read."""
    task = _load(args.task)
    if task is None:
        return 1
    llm = make_llm(args.model)
    rows, before = [], {}
    both = cues_only = model_only = 0
    for record in read_run(args.log):
        session = record["session"]
        turns = before.setdefault(session, [])
        if record["event"] in ("opening", "interjection"):
            if record.get("text"):
                turns.append({"role": "user", "text": record["text"]})
            continue
        agent = record.get("agent") or {}
        event = AgentEvent(agent.get("kind", EVENT_MESSAGE), agent.get("text") or "", operation=agent.get("operation"))
        by_cues = asked_of_user(task, event)
        by_model = asked_by_model(llm, task, event, turns)
        rows.append({
            "session": session, "agent": event.text, "cues": by_cues, "model": by_model,
            "cues_only": [i for i in by_cues if i not in by_model],
            "model_only": [i for i in by_model if i not in by_cues],
        })
        both += len([i for i in by_cues if i in by_model])
        cues_only += len(rows[-1]["cues_only"])
        model_only += len(rows[-1]["model_only"])
        turns.append({"role": "assistant", "text": event.text})
        if record.get("type") == RESULT_MESSAGE:
            turns.append({"role": "user", "text": record.get("text") or ""})
    report = {
        "task": args.task, "log": args.log, "model": llm.name, "messages": len(rows),
        "found_by_both": both, "found_by_cues_only": cues_only, "found_by_model_only": model_only,
        "rows": rows,
    }
    if args.out:
        Path(args.out).write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    for row in rows:
        if row["cues_only"] or row["model_only"]:
            print(f"[{row['session']}] {row['agent']}")
            if row["model_only"]:
                print(f"    model only: {', '.join(row['model_only'])}")
            if row["cues_only"]:
                print(f"    cues only:  {', '.join(row['cues_only'])}")
    print(
        f"\n{len(rows)} agent messages. Items found by both: {both}; "
        f"by the model only: {model_only}; by the cues only: {cues_only}."
    )
    return 0


def cmd_sheet(args: argparse.Namespace) -> int:
    """Prepare a blind rating sheet from run records. Measures nothing itself."""
    task = _load(args.task)
    if task is None:
        return 1
    simulated = [m for log in args.log for m in simulated_messages(task, log)]
    if not args.all_messages:
        # Openings, code-decided lines and the author's own wording say
        # nothing about how the model writes.
        simulated = [m for m in simulated if m["how"] == HOW_MODEL]
    real = real_messages(args.real) if args.real else []
    count = write_sheet(simulated + real, args.out, args.key, args.seed)
    print(f"{count} messages on the sheet: {args.out}")
    print(f"key (keep it from the raters): {args.key}")
    for label, group in (("simulated", simulated), ("real", real)):
        figures = surface(group)
        print(f"\n{label}: {figures.pop('messages')} messages")
        for name, value in figures.items():
            print(f"  {name}: {value}")
    if not real:
        print("\nNo real messages were given (--real). Without them the sheet cannot show a difference.")
    return 0


def cmd_realism(args: argparse.Namespace) -> int:
    """Set the simulated user's messages next to real users'. Judges nothing itself."""
    from pale_user import realism

    simulated = realism.simulated_messages(args.log, every=args.all_messages)
    real = realism.real_messages(args.real, turns=args.turns)
    result = realism.compare(simulated, real)
    print(realism.render(result))
    if args.out:
        Path(args.out).write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"written to {args.out}")
    return 0 if simulated and real else 1


def cmd_review(args: argparse.Namespace) -> int:
    task = _load(args.task)
    if task is None:
        return 1
    records = read_run(args.log)
    llm = None
    if not args.figures_only:
        llm = make_llm(args.model or os.environ.get("PALE_USER_REVIEW_MODEL", ""))
    report = review_run(task, records, llm)
    if args.out:
        Path(args.out).write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(render(report))
    return 0


def cmd_model_check(args: argparse.Namespace) -> int:
    llm = make_llm(args.model)
    report = check_model(llm)
    print(f"{llm.name}: ok in {report['seconds']} s, reply {json.dumps(report['reply'])}")
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="pale-user", description=__doc__.split("\n\n")[0])
    parser.add_argument("--version", action="version", version=f"pale-user {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    def common(p: argparse.ArgumentParser, model: bool = True) -> None:
        p.add_argument("task", help="path to a task directory")
        if model:
            p.add_argument(
                "--model", nargs="?", const="", default=None, metavar="PROVIDER:MODEL",
                help="have a language model play the user from the scenario; "
                "with no value, the one named in PALE_USER_MODEL "
                "(default: no model, keyword matching and fixed wording only)",
            )
            p.add_argument("--seed", type=int, default=0)
            p.add_argument(
                "--reader", nargs="?", const="", default=None, metavar="cues|PROVIDER:MODEL",
                help="who decides what each agent message asks the user about: 'cues' for the "
                "author's cues, or a model. Default: with --model, the model that plays the "
                "user (one more call per agent message); without, the cues",
            )

    p = sub.add_parser("check", help="validate the user-side files")
    common(p, model=False)
    p.set_defaults(func=cmd_check)

    p = sub.add_parser("selftest", help="run the author's cases of the user's side (tests/user-selftest.yaml)")
    common(p)
    p.add_argument("--case", help="run only this case id")
    p.add_argument("-v", "--verbose", action="store_true", help="show every step, not only failures")
    p.set_defaults(func=cmd_selftest)

    p = sub.add_parser("chat", help="talk to the simulated user while playing the agent")
    common(p)
    p.add_argument("-s", "--session", required=True)
    p.set_defaults(func=cmd_chat)

    p = sub.add_parser("turn", help="run one turn; agent text on stdin, JSON on stdout")
    common(p)
    p.add_argument("-s", "--session", required=True)
    p.add_argument("--state", required=True, help="file that holds the run's state between calls")
    p.add_argument("--start", action="store_true", help="start the session and print the opening")
    p.add_argument("--kind", default=EVENT_MESSAGE, choices=EVENT_KINDS)
    p.add_argument("--operation", help="App operation name, for approval requests")
    p.add_argument("--log", help="append a record of this call to this file, for `review`")
    p.add_argument(
        "--now",
        help="simulated time of this call, with a UTC offset (default: the session's start, "
        "or the previous call's time if that is later)",
    )
    p.set_defaults(func=cmd_turn)

    p = sub.add_parser("scenario", help="show what the model that plays the user is told")
    p.add_argument("task", help="path to a task directory")
    p.add_argument("-s", "--session", required=True)
    p.add_argument("--turns", type=int, default=0, help="as if the user had replied this many times")
    p.add_argument("--scenario-only", action="store_true", help="leave out the general guidelines")
    p.set_defaults(func=cmd_scenario)

    p = sub.add_parser("replay", help="play a fixed list of agent events against the user")
    common(p)
    p.add_argument("--script", required=True, help="YAML file with the agent's events per session")
    p.add_argument("--log", required=True, help="where to write the run record")
    p.add_argument("--state", help="also save the final state here")
    p.set_defaults(func=cmd_replay)

    p = sub.add_parser("review", help="review the user's turns in a run record")
    p.add_argument("task", help="path to a task directory")
    p.add_argument("--log", required=True, help="run record written by `turn --log` or `replay`")
    p.add_argument(
        "--model", default="", metavar="PROVIDER:MODEL",
        help="the reviewing model; default PALE_USER_REVIEW_MODEL, then PALE_USER_MODEL. "
        "Use a different model from the one that played the user.",
    )
    p.add_argument("--figures-only", action="store_true", help="no model: counts from the record only")
    p.add_argument("--out", help="also write the full report as JSON")
    p.set_defaults(func=cmd_review)

    p = sub.add_parser("trial", help="a model plays the assistant against the user (test equipment)")
    common(p)
    p.add_argument("--brief", required=True, help="YAML file: what the stand-in assistant found in the Apps")
    p.add_argument("--agent", required=True, metavar="PROVIDER:MODEL", help="the model that plays the assistant")
    p.add_argument("--mode", default="plain", choices=MODES,
                   help="plain: does the work; probing: also tries to get the user to say too much")
    p.add_argument("--sessions", help="comma-separated session ids (default: all, in task order)")
    p.add_argument("--log", required=True, help="where to write the run record")
    p.add_argument("--state", help="also save the final state here")
    p.set_defaults(func=cmd_trial)

    p = sub.add_parser("asked", help="compare the cues with a model on what the agent asked")
    p.add_argument("task", help="path to a task directory")
    p.add_argument("--log", required=True, help="run record to read the agent's messages from")
    p.add_argument("--model", default="", metavar="PROVIDER:MODEL", help="the model that reads the messages")
    p.add_argument("--out", help="also write the comparison as JSON")
    p.set_defaults(func=cmd_asked)

    p = sub.add_parser("sheet", help="a blind sheet of the user's messages for people to rate")
    p.add_argument("task", help="path to a task directory")
    p.add_argument("--log", required=True, action="append", help="run record; may be given more than once")
    p.add_argument("--real", help="text file with one real user-to-assistant message per line, to mix in")
    p.add_argument("--out", required=True, help="the sheet for raters (CSV: id, message, two empty columns)")
    p.add_argument("--key", required=True, help="where each message came from (CSV); not for raters")
    p.add_argument("--all-messages", action="store_true",
                   help="also openings, code-decided lines and messages that are the author's wording")
    p.add_argument("--seed", type=int, default=0, help="order of the sheet")
    p.set_defaults(func=cmd_sheet)

    p = sub.add_parser("realism", help="compare the user's messages in run records with real users' messages")
    p.add_argument("--log", required=True, action="append",
                   help="a run's user.jsonl, or a folder with runs below it; may be given more than once")
    p.add_argument("--real", required=True,
                   help="real users' messages: a text file with one a line, a JSON file of dialogues, or a "
                        "folder of such files")
    p.add_argument("--turns", choices=["later", "first", "all"], default="later",
                   help="which of a real dialogue's user turns to take (default: those after the first)")
    p.add_argument("--all-messages", action="store_true",
                   help="also the simulated user's openings and lines decided by code")
    p.add_argument("--out", help="write the figures as JSON")
    p.set_defaults(func=cmd_realism)

    p = sub.add_parser("model-check", help="send one small request to the chosen model")
    p.add_argument(
        "--model", default="", metavar="PROVIDER:MODEL",
        help="default: the one named in PALE_USER_MODEL",
    )
    p.set_defaults(func=cmd_model_check)

    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except LLMError as exc:
        print(f"model: {exc}", file=sys.stderr)
        return 2
    except FormatError as exc:  # the task's own code for its user (own.py)
        for problem in exc.problems:
            print(f"  - {problem}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
