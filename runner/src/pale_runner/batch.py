"""Many runs: several tasks, several agents, each pair run several times.

One run is one directory, as `run_task` writes it. A batch lays the runs out
as `<out>/<task>/<agent>/<number>/` and runs them side by side. Runs do not
share anything: each has its own Apps, state directory, agent and simulated
user. A run differs from its neighbours only in its number and its seed.

The summary is made from the run directories and nothing else, so it can be
made again at any time, and a batch that was interrupted can be continued:
runs that already have a `run.json` are not made again.

Every run is checked with `verify` before it is counted. A run counts as
`clean` when it completed, has no faults and its record agrees with Core's
audit. Only clean runs are evidence about an agent; the others are listed
with the reason.

A run that used up its budget is clean: its record is whole and shows what the
agent achieved within the budget. Such runs are counted and pointed out.

For a task with a rubric each run has a grade (`grade.json`). The summary
counts them as the project's validation rules do: how many of the graded runs
passed, and the mean of the runs' scores as a percentage of the points. Runs
whose grade has open items are not in either figure. Hinted runs show that a
task can be done and are never counted together with unhinted ones.

How steady an agent is shows in pass^k (as in tau-bench): the chance that k
runs of a task, drawn from the graded runs, all pass. With n graded runs of
which c passed it is C(c, k) / C(n, k); pass^1 is the share of runs passed.
Per agent it is the mean over its tasks that have at least k graded runs. An
agent that passes three runs in four has pass^1 0.75 and pass^4 0: a person
whose assistant gets it wrong one time in four cannot rely on it.
"""

from __future__ import annotations

import json
import re
import threading
from math import comb
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

from pale_runner import failures
from pale_runner.harness import shown_spec
from pale_runner.grading import GRADE
from pale_runner.verify import verify

ACCOUNT_FAULT = "agent_account"  # session.ACCOUNT: the model's server refused the key or the account

SUMMARY = "batch.json"
ERROR = "error.txt"  # a run that could not be made at all leaves this in place of a record
NOT_REFUSED = ("ok", "committed", "ready", "transport_error")
MEANS = ("agent_turns", "tool_calls", "changes_committed", "calls_refused", "user_messages", "agent_seconds",
         # How much the agent asked of the user and contacted them on its own
         # (run.json, each session's `asked` and `notifications`).
         "asked_messages", "asked_again", "notifications")


def _count(session: Dict[str, Any], key: str) -> float:
    """One of MEANS in one session of run.json; `asked_<x>` is `asked.<x>`."""
    if key.startswith("asked_"):
        return (session.get("asked") or {}).get(key[len("asked_"):], 0)
    return session.get(key, 0)


@dataclass(frozen=True)
class Job:
    task: str  # path of the task directory
    agent: str  # the agent as it was asked for, e.g. "claude-code:claude-sonnet-5-5"
    number: int  # 1, 2, ... within its task and agent
    out: Path


def label(text: str) -> str:
    """A name usable as a directory."""
    return re.sub(r"[^A-Za-z0-9._-]+", "-", text).strip("-") or "unnamed"


def plan(tasks: Sequence[str], agents: Sequence[str], runs: int, out: Any) -> List[Job]:
    if runs < 1:
        raise ValueError("a batch needs at least one run of each task")
    names = [Path(task).resolve().name for task in tasks]
    for group, what in ((names, "tasks"), ([label(shown_spec(a)) for a in agents], "agents")):
        twice = sorted({name for name in group if group.count(name) > 1})
        if twice:
            raise ValueError(f"two {what} would share the directory name {twice}")
    if not names or not agents:
        raise ValueError("a batch needs at least one task and one agent")
    return [Job(task, agent, number, Path(out) / name / label(shown_spec(agent)) / f"{number:02d}")
            for task, name in zip(tasks, names) for agent in agents for number in range(1, runs + 1)]


def run_batch(jobs: Sequence[Job], start: Callable[[Job], Dict[str, Any]], workers: int = 1,
              resume: bool = False, echo: Callable[[str], None] = print) -> bool:
    """Make every run. `start(job)` makes one and returns its `run.json`.

    A run that raises leaves `error.txt` in its directory and the batch goes
    on: one task that cannot be loaded must not cost the other runs. One thing
    does end it: a run the model's server refused for its key or its account
    (no credit left, a key that is not valid). The runs not yet started would
    be refused the same way, so they are not started. Returns whether that
    happened; started again with `resume`, the batch makes the runs it lacks.
    """
    refused = threading.Event()  # a run was refused for the key or the account: no further run is started

    def one(job: Job) -> str:
        if resume and (job.out / "run.json").exists():
            return "kept"
        if refused.is_set():
            return "not started: the model's server refused the key or the account in an earlier run"
        job.out.mkdir(parents=True, exist_ok=True)
        (job.out / ERROR).unlink(missing_ok=True)
        try:
            result = start(job)
        except BaseException as exc:  # noqa: BLE001
            (job.out / ERROR).write_text(
                f"{exc.__class__.__name__}: {exc}\n\n{traceback.format_exc()}", encoding="utf-8")
            if isinstance(exc, KeyboardInterrupt):
                raise
            return f"not made: {exc.__class__.__name__}: {exc}"
        if any(str(fault).endswith(":" + ACCOUNT_FAULT) for fault in result.get("faults") or []):
            refused.set()
            return f"stopped: {result.get('problem')}"
        return result["status"] + (f", faults {result['faults']}" if result.get("faults") else "")

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        waiting = {pool.submit(one, job): job for job in jobs}
        for done, future in enumerate(as_completed(waiting), 1):
            job = waiting[future]
            echo(f"[{done}/{len(jobs)}] {job.out}: {future.result()}")
    return refused.is_set()


def run_row(run: Path) -> Dict[str, Any]:
    """One run, as the summary counts it."""
    summary = json.loads((run / "run.json").read_text(encoding="utf-8"))
    problems = [problem for check in verify(run) for problem in check.problems]
    sessions = summary.get("sessions", [])
    row: Dict[str, Any] = {
        "run": str(run), "status": summary["status"], "faults": summary.get("faults", []),
        "verified": not problems, "sessions_run": len([s for s in sessions if s.get("ended_by")]),
        "sessions_not_run": summary.get("sessions_not_run", []),
        "turns_without_usage": sum(s.get("turns_without_usage", 0) for s in sessions),
        "notes": sorted({note for s in sessions for note in s.get("notes", [])}),
        "user_not_contacted": [s["session"] for s in sessions
                               if s.get("opened_by") != "user" and not s.get("user_contacted")],
    }
    for key in MEANS:
        row[key] = round(sum(_count(s, key) for s in sessions), 3)
    # Sessions in which the user ran out of patience (pale_user Patience).
    row["out_of_patience"] = [s["session"] for s in sessions if s.get("out_of_patience")]
    # Which calls were refused, by whom: {"notes.update permission_denied": 2}.
    row["refused"] = {"apps": {}, "runner": {}}
    for line in (run / "conversation.jsonl").read_text(encoding="utf-8").splitlines():
        item = json.loads(line)
        status = item.get("result", {}).get("status") if item.get("role") == "tool_result" else None
        if status is not None and status not in NOT_REFUSED:
            counts = row["refused"]["apps" if item.get("app") else "runner"]
            key = f"{item['tool']} {status}"
            counts[key] = counts.get(key, 0) + 1
    usage: Dict[str, float] = {}
    for session in sessions:
        for key, value in (session.get("usage") or {}).items():
            usage[key] = round(usage.get(key, 0) + value, 6)
    row["usage"] = usage
    row["clean"] = summary["status"] == "completed" and not row["faults"] and row["verified"]
    # Whose failure it was, each side once (failures.py); a record that does not verify is the runner's.
    row["failed"] = failures.sources(failures.of_run(summary)) or ([] if row["verified"] else [failures.RUNNER])
    row["hinted"] = bool(summary.get("hinted"))
    budget = summary.get("budget") or {}
    row["budget_exhausted"] = budget.get("exhausted")
    row["budget_not_measured"] = budget.get("turns_not_measured") or {}
    # What a run was made with, apart from its seed: runs that are counted
    # together must agree in it.
    served = summary.get("served") or {}
    row["made_with"] = {
        "agent": summary.get("agent"), "user": summary.get("user"),
        # The task, the infrastructure, and who answered on each side; None in
        # a record made before these were written.
        "task": summary.get("task_sha256"), "infra": (summary.get("infra") or {}).get("commit"),
        **{f"{side}.{key}": (served.get(side) or {}).get(key) for side in ("agent", "user")
           for key in ("models", "program", "effort")},
        "runtime": (summary.get("runtime") or {}).get("commit"), "registry": summary.get("registry"),
        **{f"options.{key}": value for key, value in sorted((summary.get("options") or {}).items()) if key != "seed"},
    }
    # The grade as it was made for this record; None for a task without a rubric.
    row["grade"] = None
    if (run / GRADE).exists():
        graded = json.loads((run / GRADE).read_text(encoding="utf-8"))
        if graded.get("gradable"):
            row["grade"] = {key: graded[key] for key in ("score", "total", "percent", "passed", "not_graded")}
            row["grade"].update({key: graded.get(key) for key in ("rubric_sha256", "judge", "judge_votes")},
                                judge_split=graded.get("judge_split") or [])
    if not row["clean"]:
        problem = summary.get("problem") or ""
        row["why_not_clean"] = f"faults {row['faults']}" + (f": {problem}" if problem else "") if row["faults"] else \
            problem if summary["status"] != "completed" else f"record not verified: {problems[0]}"
    return row


def _task_refusals(groups: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """For one task: each kind of call the Apps refused, and how widely.

    A refusal that every agent met in every run is most likely a property of
    the task (its policy, its data), not of an agent. It is marked, so that
    the author looks at the task before anyone reads the count as behaviour.
    """
    rows = [(group["agent"], row) for group in groups for row in group["rows"] if row["clean"]]
    agents = sorted({agent for agent, _ in rows})
    kinds = sorted({kind for _, row in rows for kind in row["refused"]["apps"]})
    out = []
    for kind in kinds:
        met = [(agent, row["refused"]["apps"][kind]) for agent, row in rows if kind in row["refused"]["apps"]]
        out.append({
            "call": kind, "calls": sum(n for _, n in met), "runs_with": len(met), "runs": len(rows),
            "agents_with": len({agent for agent, _ in met}), "agents": len(agents),
            # One run shows nothing either way.
            "in_every_run": len(rows) >= 2 and len(met) == len(rows),
        })
    return sorted(out, key=lambda r: (-r["runs_with"], r["call"]))


def pass_k(graded: int, passed: int) -> Dict[str, float]:
    """pass^k of one task for k = 1 .. graded: C(passed, k) / C(graded, k)."""
    return {str(k): round(comb(passed, k) / comb(graded, k), 4) for k in range(1, graded + 1)}


def steadiness(groups: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Per agent, pass^k as the mean over its tasks with at least k graded
    runs. Hinted runs are left out: they do not measure the agent."""
    out = []
    for agent in sorted({g["agent"] for g in groups}):
        mine = [g for g in groups if g["agent"] == agent and g.get("hinted") is False and g.get("graded")]
        if not mine:
            continue
        most = max(g["graded"] for g in mine)
        values = {}
        for k in range(1, most + 1):
            counted = [g["pass_k"][str(k)] for g in mine if g["graded"] >= k]
            values[str(k)] = {"pass": round(sum(counted) / len(counted), 4), "tasks": len(counted)}
        out.append({"agent": agent, "tasks": len(mine), "pass_k": values})
    return out


def summarize(out: Any) -> Dict[str, Any]:
    """Read every run under `out` and count. Writes `batch.json` there."""
    out = Path(out)
    groups: List[Dict[str, Any]] = []
    for task in sorted(p for p in out.iterdir() if p.is_dir()):
        for agent in sorted(p for p in task.iterdir() if p.is_dir()):
            runs = sorted(p for p in agent.iterdir() if p.is_dir())
            rows = [run_row(run) for run in runs if (run / "run.json").exists()]
            not_made = [str(run) for run in runs if not (run / "run.json").exists()]
            if not rows and not not_made:
                continue
            clean = [row for row in rows if row["clean"]]
            group: Dict[str, Any] = {
                "task": task.name, "agent": agent.name, "runs": len(rows), "clean": len(clean),
                "not_made": not_made, "rows": rows,
                # Means over the clean runs only: the others are not evidence about the agent.
                "mean": {key: round(sum(r[key] for r in clean) / len(clean), 2) for key in MEANS} if clean else {},
            }
            # Whole grades of clean runs. A grade with open items has no percentage yet.
            graded = [r["grade"] for r in clean if r["grade"] and r["grade"]["percent"] is not None]
            group["graded"] = len(graded)
            group["passed"] = len([g for g in graded if g["passed"]])
            group["mean_percent"] = round(sum(g["percent"] for g in graded) / len(graded), 2) if graded else None
            group["pass_k"] = pass_k(len(graded), group["passed"])
            group["grades_open"] = len([r for r in clean if r["grade"] and r["grade"]["percent"] is None])
            group["judge_split"] = len([r for r in clean if r["grade"] and r["grade"]["judge_split"]])
            group["budget_exhausted"] = len([r for r in clean if r["budget_exhausted"]])
            group["out_of_patience"] = len([r for r in clean if r["out_of_patience"]])
            group["budget_not_measured"] = len([r for r in rows if r["budget_not_measured"]])
            # Runs the agent's model ended by never giving a step in the JSON loop's
            # form: faults, and not counted, but about the model, not an outage.
            # The runs that are not clean, counted by the side that failed: {"gateway": 3, "environment": 1}.
            group["failed"] = {side: count for side in failures.SOURCES
                               if (count := len([r for r in rows if not r["clean"] and side in r["failed"]]))}
            group["format_faults"] = len([r for r in rows if any(f.endswith(":agent_format") for f in r["faults"])])
            kinds = {r["hinted"] for r in rows}
            group["hinted"] = kinds.pop() if len(kinds) == 1 else "mixed" if kinds else False
            costs = [r["usage"]["cost_usd"] for r in rows if "cost_usd" in r["usage"]]
            # What was spent, clean or not. None when no run reported a cost.
            group["cost_usd"] = round(sum(costs), 4) if costs else None
            group["runs_without_full_usage"] = len([r for r in rows if r["turns_without_usage"]])
            groups.append(group)
    tasks = sorted({group["task"] for group in groups})
    refusals = {task: _task_refusals([g for g in groups if g["task"] == task]) for task in tasks}
    summary = {"schema": "pale.batch/0.1", "out": str(out), "groups": groups, "refusals_by_task": refusals,
               "agents": steadiness(groups)}
    (out / SUMMARY).write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return summary


def render(summary: Dict[str, Any]) -> str:
    head = ["task", "agent", "runs", "clean", "passed", "score %", "turns", "calls", "changes", "refused",
            "asked", "again", "notified", "agent s", "cost $"]
    table: List[List[str]] = [head]
    after: List[str] = []
    for group in summary["groups"]:
        mean = group["mean"]
        shown = [str(mean.get(key, "-")) for key in ("agent_turns", "tool_calls", "changes_committed",
                                                      "calls_refused", "asked_messages", "asked_again",
                                                      "notifications", "agent_seconds")]
        cost = "-" if group["cost_usd"] is None else f"{group['cost_usd']:.2f}"
        graded = group.get("graded")
        passed = f"{group['passed']}/{graded}" if graded else "-"
        percent = f"{group['mean_percent']:g}" if graded else "-"
        table.append([group["task"], group["agent"], str(group["runs"]), str(group["clean"]), passed, percent,
                      *shown, cost])
        if group.get("hinted"):
            after.append(f"  hinted: {group['task']} / {group['agent']}"
                         + (": hinted and unhinted runs are mixed here; make them in separate batches"
                            if group["hinted"] == "mixed" else
                            ": these runs show that the task can be done; they do not measure the agent"))
        if group.get("grades_open"):
            after.append(f"  open grades: {group['task']} / {group['agent']}: {group['grades_open']} clean run(s) "
                         "have ungraded items and are in neither figure (grade them with --judge)")
        if group.get("judge_split"):
            after.append(f"  divided judge: {group['task']} / {group['agent']}: in {group['judge_split']} run(s) the "
                         "judge's votes differed on a question; the grade took the majority (see grade.json)")
        if group.get("budget_exhausted"):
            after.append(f"  budget: {group['task']} / {group['agent']}: {group['budget_exhausted']} clean run(s) "
                         "used up the budget; the agent had no further turn and the record is graded as it stands")
        if group.get("budget_not_measured"):
            after.append(f"  budget: {group['task']} / {group['agent']}: in {group['budget_not_measured']} run(s) the "
                         "agent did not report what a limit is set on for every turn; that limit was not fully kept")
        if group.get("out_of_patience"):
            after.append(f"  patience: {group['task']} / {group['agent']}: in {group['out_of_patience']} clean run(s) "
                         "the user ran out of patience with the agent's asking or contacting and left or stopped "
                         "replying (run.json: out_of_patience)")
        if group.get("format_faults"):
            after.append(f"  step format: {group['task']} / {group['agent']}: in {group['format_faults']} run(s) the "
                         "agent's model never gave a step in the JSON loop's form (agent_format); these are faults and "
                         "not counted, but they are the model's, not an outage")
        if group.get("failed"):
            after.append(f"  failed: {group['task']} / {group['agent']}: of {group['runs']} run(s), "
                         + ", ".join(f"{count} on the side of the {side}" for side, count in group["failed"].items())
                         + " (docs/running.md)")
        for row in group["rows"]:
            if not row["clean"]:
                side = f" [{', '.join(row['failed'])}]" if row.get("failed") else ""
                after.append(f"  not clean{side}: {row['run']}: {row['why_not_clean']}")
        after += [f"  not made:  {run} (see {ERROR} there)" for run in group["not_made"]]
    widths = [max(len(line[i]) for line in table) for i in range(len(head))]
    out = ["  ".join(cell.ljust(width) for cell, width in zip(line, widths)).rstrip() for line in table]
    out.append("")
    out.append("turns, calls, changes, refused and agent seconds are means per run over the clean runs "
               "(completed, no faults, record verified). cost is the sum over all runs that reported one.")
    out.append("asked is the agent's messages that asked the user something, again the things asked for after "
               "the user had answered them, notified the messages it sent on its own while the user was away; "
               "means per clean run, as the simulated user's side read the messages.")
    out.append("passed is passed runs / graded runs; score % is the mean, over the graded runs, of each run's "
               "points as a percentage of the rubric's total. '-' where the task has no rubric.")
    for entry in summary.get("agents") or []:
        shown = ", ".join(f"pass^{k} {v['pass']:g}" + (f" ({v['tasks']} tasks)" if v["tasks"] != entry["tasks"] else "")
                          for k, v in entry["pass_k"].items())
        out.append(f"steadiness of {entry['agent']} over {entry['tasks']} task(s): {shown}")
    if summary.get("agents"):
        out.append("pass^k is the chance that k graded runs of a task, drawn from those made, all pass; "
                   "per agent, the mean over its tasks with at least k graded runs (unhinted only).")
    for task, kinds in (summary.get("refusals_by_task") or {}).items():
        if not kinds:
            continue
        out += ["", f"Calls the Apps refused in {task} (clean runs):"]
        for kind in kinds:
            out.append(
                f"  {kind['call']}: {kind['calls']} calls, in {kind['runs_with']} of {kind['runs']} runs, "
                f"{kind['agents_with']} of {kind['agents']} agents"
                + ("   <- in every run: look at the task before reading this as the agent's behaviour"
                   if kind["in_every_run"] else ""))
    if after:
        out.append("")
    return "\n".join(out + after)
