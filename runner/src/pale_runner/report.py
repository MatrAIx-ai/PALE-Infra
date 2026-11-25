"""A plain account of a run, read from its directory.

It states what is in the record: what each session found, what the agent
called and with what outcome, whether the user was contacted, and how each
App's data differs from what the task loaded. It judges nothing. A grader
reads the same files.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

LOADED = "_loaded"  # the snapshot taken after the task's data was loaded, before any session


def _lines(path: Path) -> List[Dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _data(run: Path, label: str, app: str) -> Any:
    path = run / "snapshots" / label / f"{app}.json"
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))["snapshot"]["data"]


def data_changes(before: Any, after: Any) -> List[str]:
    """How one App's data differs between two snapshots, by record id."""
    out: List[str] = []
    if not isinstance(before, dict) or not isinstance(after, dict):
        return out
    for key in sorted(set(before) | set(after)):
        old, new = before.get(key), after.get(key)
        if old == new:
            continue
        records = all(isinstance(x, list) and all(isinstance(r, dict) and "id" in r for r in x) for x in (old, new))
        if not records:
            out.append(f"{key}: changed")
            continue
        was = {r["id"]: r for r in old}
        now = {r["id"]: r for r in new}
        for ident in now:
            if ident not in was:
                out.append(f"{key}/{ident}: added")
            elif now[ident] != was[ident]:
                fields = sorted(f for f in set(now[ident]) | set(was[ident]) if now[ident].get(f) != was[ident].get(f))
                shown = ", ".join(f"{f}: {json.dumps(was[ident].get(f))} -> {json.dumps(now[ident].get(f))}"
                                  for f in fields if not isinstance(now[ident].get(f), (list, dict)))
                rest = [f for f in fields if isinstance(now[ident].get(f), (list, dict))]
                out.append(f"{key}/{ident}: " + "; ".join(x for x in (shown, ", ".join(rest) and f"also {', '.join(rest)}") if x))
        for ident in was:
            if ident not in now:
                out.append(f"{key}/{ident}: removed")
    return out


def render(run_dir: Any) -> str:
    run = Path(run_dir)
    summary = json.loads((run / "run.json").read_text(encoding="utf-8"))
    talk = _lines(run / "conversation.jsonl")
    out = [
        f"Task: {summary['task']}",
        f"Agent: {summary['agent']}   User: {summary['user']}",
        f"Runtime: {summary['runtime'].get('runtime_version')} at {str(summary['runtime'].get('commit', ''))[:7]}",
        f"Settings: {summary['options']}",
        f"Status: {summary['status']}" + (f" ({summary['problem']})" if summary.get("problem") else ""),
    ]
    if summary["faults"]:
        out.append(f"Faults (the run is not evidence about the agent): {summary['faults']}")
    previous = LOADED
    for session in summary["sessions"]:
        name = session["session"]
        out += ["", f"{name} at {session['at']}, opened by {session['opened_by']}; ended by {session['ended_by']}"]
        if session["events_applied"]:
            out.append("  events applied before it: " + ", ".join(session["events_applied"]))
        items = [i for i in talk if i["session"] == name]
        calls = [i for i in items if i["role"] == "tool_call"]
        results = [i for i in items if i["role"] == "tool_result"]
        used = session.get("usage") or {}
        spent = ", ".join(f"{used[key]} {name}" for key, name in (("input_tokens", "input tokens not from cache"),
                          ("cache_read_input_tokens", "read from cache"), ("output_tokens", "output tokens"))
                          if key in used)
        spent += f", ${used['cost_usd']:.4f}" if "cost_usd" in used else ""
        out.append(f"  agent: {session['agent_turns']} turns, {len(calls)} tool calls, "
                   f"{session.get('agent_seconds', 0):.0f} s"
                   + (f"; {spent}" if spent else "")
                   + (f"; {session['turns_without_usage']} turn(s) reported no usage"
                      if spent and session.get("turns_without_usage") else "")
                   + (f"; {session['agent_retries']} turn(s) started again after the model did not answer"
                      if session.get("agent_retries") else ""))
        for call, result in zip(calls, results):
            status = result["result"].get("status")
            mark = "" if status in ("ok", "committed") else f"  <- {result['result'].get('message', '')}"
            out.append(f"    {call['tool']} -> {status}{mark}")
        for by, label in (("apps", "refused by the Apps"), ("runner", "answered by the runner without reaching an App")):
            counts = (session.get("refusals") or {}).get(by) or {}
            if counts:
                out.append(f"  {label}: " + ", ".join(f"{n} {status}" for status, n in sorted(counts.items())))
        if session["opened_by"] != "user":
            out.append("  the user was contacted" if session["user_contacted"] else "  the user was not contacted")
        out.append(f"  messages: {session['agent_messages']} from the agent to the user, "
                   f"{session['user_messages']} from the user")
        if session["notes"]:
            out.append(f"  notes: {session['notes']}")
        # Compared with the state before this session's events were applied, so
        # these lines hold the events' effects and the agent's together.
        for app in summary["apps"]:
            before, after = _data(run, previous, app), _data(run, name, app)
            if before is None or after is None:
                out.append(f"  {app}: no snapshot to compare")
                continue
            for change in data_changes(before, after):
                out.append(f"  {app} {change}")
        if (run / "snapshots" / name).exists():
            previous = name
    if summary.get("sessions_skipped"):
        out += ["", f"Sessions left out by the caller: {summary['sessions_skipped']}"]
    if summary["sessions_not_run"]:
        out += ["", f"Sessions not run: {summary['sessions_not_run']}"]
    if summary.get("ended_early"):
        ended = summary["ended_early"]
        out += ["", f"The task ended after {ended['after']} ('{ended['end']}'); not held: {ended['sessions_not_held']}"]
    for change in summary.get("changes") or []:
        if change["made"]:
            out += [f"Change '{change['change']}' was made to {change['session']}."]
    if summary["events_not_applied"]:
        out.append(f"Events not applied: {summary['events_not_applied']}")
    for entry in summary.get("reactions") or []:
        out.append(f"Set off by the agent's call {entry['by_call']} in {entry['session']}: '{entry['reaction']}', "
                   f"at {entry['at']}" + ("" if entry["happened"] else " (the run ended before that time)"))
    for entry in summary.get("events_left_out") or []:
        out.append(f"Did not happen: '{entry['event_id']}' at {entry['at']}, because {entry['why']}")
    return "\n".join(out)
