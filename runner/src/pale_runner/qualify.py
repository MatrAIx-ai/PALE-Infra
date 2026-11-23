"""Does a task meet the project's thresholds for difficulty?

The project's contribution rules ("Task difficulty and validation") ask, for
each designated model separately:

- at least one independent unhinted rollout, five recommended;
- none of the rollouts passes the task (`0/n`);
- the mean of the rollouts' scores, each as a percentage of the available
  points, is below 50% for an accepted task and below 30% for a flagship
  task; exactly 50% or 30% does not meet the cutoff;
- a separate hinted run reaches 100% and passes;
- task, rubric, model configuration and budget are frozen for the batch.

`qualify` reads the runs of one or more batches and says, for each task and
each model, whether each of these holds, does not hold, or cannot be said from
the runs there are. It selects nothing: the rules ask for every trace and
score, so a clean run that could not be graded in full leaves the question
open instead of being left out. Runs that are not clean are left out and
listed, as the rules say that faults of the infrastructure do not establish
difficulty.

Three things here are this runner's reading where the rules do not spell it
out, and are for the project to confirm:

- the hinted requirement is met by one hinted run at 100% that passes; every
  hinted run is counted and shown;
- "frozen" is checked as: one rubric, one judge, and the same settings in
  every counted run of a task and model, the seed apart;
- a run that used up its budget counts, since the rules put the budget among
  the conditions of the task.

Which models are designated is the project's roster. Without a roster the
result is per model; with one (`roster`), a task qualifies when every model of
the roster meets the thresholds.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence

from pale_runner.batch import label, summarize
from pale_runner.harness import shown_spec

ACCEPTED, FLAGSHIP = 50.0, 30.0  # mean score, in percent, a task must stay below
RECOMMENDED = 5  # unhinted rollouts per model
MET, NOT_MET, OPEN = "met", "not met", "open"
SCHEMA = "pale.qualification/0.1"


def _criterion(name: str, state: Optional[bool], found: str) -> Dict[str, Any]:
    return {"name": name, "state": {True: MET, False: NOT_MET, None: OPEN}[state], "found": found}


def _whole(row: Dict[str, Any]) -> bool:
    return bool(row["grade"]) and row["grade"]["percent"] is not None


def _differences(rows: Sequence[Dict[str, Any]]) -> List[str]:
    """Where the counted runs were not made and graded in the same way."""
    out: List[str] = []
    for key, name in (("rubric_sha256", "the rubric"), ("judge", "the judge"), ("judge_votes", "the judge's votes")):
        if len({str(row["grade"].get(key)) for row in rows}) > 1:
            out.append(name)
    keys = sorted({key for row in rows for key in row["made_with"]})
    out += [key for key in keys if len({repr(row["made_with"].get(key)) for row in rows}) > 1]
    return out


def _model(task: str, agent: str, rows: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    clean = [row for row in rows if row["clean"]]
    left_out = [{"run": row["run"], "why": row["why_not_clean"]} for row in rows if not row["clean"]]
    plain = [row for row in clean if not row["hinted"]]
    hinted = [row for row in clean if row["hinted"]]
    valid = [row for row in plain if _whole(row)]
    waiting = len(plain) - len(valid)  # clean unhinted runs without a whole grade
    n = len(valid)
    passes = len([row for row in valid if row["grade"]["passed"]])
    mean = round(sum(row["grade"]["percent"] for row in valid) / n, 2) if n else None

    why_waiting = f"{waiting} clean unhinted run(s) have no whole grade, and a run cannot be left out"
    criteria = [_criterion(
        "unhinted rollouts", None if waiting or not n else True,
        why_waiting if waiting else f"{n} (at least 1; {RECOMMENDED} recommended)" if n else "none that can be counted")]
    # One pass decides this whatever the ungraded runs turn out to be.
    criteria.append(_criterion(
        "none passes", False if passes else None if waiting or not n else True,
        f"{passes}/{n} passed" + (f"; {why_waiting}" if waiting and not passes else "") if n else "no graded run"))
    criteria.append(_criterion(
        f"mean score below {ACCEPTED:g}%", None if waiting or not n else mean < ACCEPTED,
        "no graded run" if not n else f"{mean:g}%" + (f" so far; {why_waiting}" if waiting else "")))
    full = [row for row in hinted if _whole(row) and row["grade"]["percent"] == 100 and row["grade"]["passed"]]
    # Open with no hinted run, or while a hinted run that might be the one is not graded in full.
    reached = True if full else None if not hinted or not all(_whole(row) for row in hinted) else False
    criteria.append(_criterion(
        "a hinted run reaches 100% and passes", reached,
        f"{len(full)} of {len(hinted)} hinted run(s)" if hinted else "no clean hinted run"))
    counted = valid + [row for row in hinted if _whole(row)]
    differences = _differences(counted)
    criteria.append(_criterion(
        "one rubric and the same settings in every counted run", None if not counted else not differences,
        "the runs differ in: " + ", ".join(differences) if differences else
        f"{len(counted)} run(s) agree" if counted else "no run to compare"))

    states = [criterion["state"] for criterion in criteria]
    verdict = NOT_MET if NOT_MET in states else OPEN if OPEN in states else MET
    notes: List[str] = []
    spent = len([row for row in counted if row["budget_exhausted"]])
    if spent:
        notes.append(f"{spent} counted run(s) used up the budget")
    if any(row["budget_not_measured"] for row in counted):
        notes.append("a budget was set on a number the agent did not report for every turn; it was not fully kept")
    split = len([row for row in counted if row["grade"]["judge_split"]])
    if split:
        notes.append(f"in {split} counted run(s) the judge's votes differed on a question")
    once = len([row for row in counted if row["grade"]["judge"] and row["grade"]["judge_votes"] == 1])
    if once:
        notes.append(f"{once} counted run(s) were judged with one vote, which does not show whether the judge is steady")
    return {
        "task": task, "model": agent, "verdict": verdict,
        # A flagship task meets everything an accepted task does, with the lower cutoff.
        "flagship": verdict == MET and mean < FLAGSHIP,
        "unhinted": {"counted": n, "passed": passes, "mean_percent": mean, "without_whole_grade": waiting},
        "hinted": {"runs": len(hinted), "full_score_and_passed": len(full)},
        "criteria": criteria, "notes": notes, "left_out": left_out,
    }


def qualify(outs: Sequence[Any], roster: Sequence[str] = ()) -> Dict[str, Any]:
    """Read the runs under each batch directory in `outs` and compare them
    with the thresholds. `roster` names the designated models, as the agents
    were given to `batch`."""
    rows: Dict[tuple, List[Dict[str, Any]]] = {}
    for out in outs:
        for group in summarize(out)["groups"]:
            rows.setdefault((group["task"], group["agent"]), []).extend(group["rows"])
    models = [_model(task, agent, found) for (task, agent), found in sorted(rows.items())]
    wanted = [label(shown_spec(name)) for name in roster]
    tasks = []
    for task in sorted({model["task"] for model in models}):
        mine = {model["model"]: model for model in models if model["task"] == task}
        entry: Dict[str, Any] = {"task": task, "models_met": [name for name, m in mine.items() if m["verdict"] == MET]}
        if wanted:
            absent = [name for name in wanted if name not in mine]
            states = [mine[name]["verdict"] for name in wanted if name in mine]
            entry["roster_missing"] = absent
            entry["verdict"] = (NOT_MET if NOT_MET in states else OPEN if absent or OPEN in states else MET)
            entry["flagship"] = entry["verdict"] == MET and all(mine[name]["flagship"] for name in wanted)
        tasks.append(entry)
    return {"schema": SCHEMA, "batches": [str(out) for out in outs], "roster": wanted,
            "thresholds": {"accepted_below_percent": ACCEPTED, "flagship_below_percent": FLAGSHIP,
                           "rollouts_recommended": RECOMMENDED},
            "tasks": tasks, "models": models}


def qualified(result: Dict[str, Any]) -> bool:
    """Every task met its thresholds: for its roster when there is one, else
    for every model it was run with."""
    if result["roster"]:
        return bool(result["tasks"]) and all(task["verdict"] == MET for task in result["tasks"])
    return bool(result["models"]) and all(model["verdict"] == MET for model in result["models"])


def render(result: Dict[str, Any]) -> str:
    out: List[str] = []
    for task in result["tasks"]:
        out.append(f"{task['task']}")
        for model in (m for m in result["models"] if m["task"] == task["task"]):
            tier = ", and the flagship cutoff" if model["flagship"] else ""
            out.append(f"  {model['model']}: {model['verdict'].upper()}{tier}")
            width = max(len(criterion["name"]) for criterion in model["criteria"])
            for criterion in model["criteria"]:
                out.append(f"    {criterion['state']:<7}  {criterion['name']:<{width}}  {criterion['found']}")
            out += [f"    note: {note}" for note in model["notes"]]
            out += [f"    left out, not clean: {row['run']}: {row['why']}" for row in model["left_out"]]
        if result["roster"]:
            missing = f"; no runs of {', '.join(task['roster_missing'])}" if task["roster_missing"] else ""
            tier = " as a flagship task" if task.get("flagship") else ""
            out.append(f"  for the roster: {task['verdict'].upper()}{tier}{missing}")
        else:
            out.append("  no roster was given: each model is judged by itself. A task qualifies when every "
                       "designated model meets the thresholds (--roster).")
        out.append("")
    out.append(f"'{OPEN}' means the runs there are do not settle it. Thresholds: no unhinted rollout passes, mean "
               f"score below {ACCEPTED:g}% (flagship {FLAGSHIP:g}%), a hinted run at 100% that passes.")
    return "\n".join(out)
