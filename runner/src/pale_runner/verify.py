"""Checks a run's record against itself and against Core's own audit.

A run leaves two accounts of what happened in the Apps, written by two
programs. The runner wrote every Infra operation and every tool call of the
agent. Core wrote, into each App's state, an audit entry for every call it
received, with who made it, the outcome, the App's clock and its version
before and after. `verify` reads both and checks that they tell one story:

- every call the runner recorded as reaching an App is in that App's audit,
  in the same order, with the same tool, outcome, simulated time and version;
- the audit holds no call the runner did not record: nothing reached an App
  around the runner;
- every Infra operation and every message delivered through Messaging is in
  the audit likewise;
- the record is whole (entries in order, a result for every call) and the
  counts in `run.json` are the counts of the record;
- after each session's preparation every App stood at the session's time.

It judges nothing about the agent. A record that passes says what happened;
a record that fails must not be graded.

The audit is read from the snapshot taken when the run closed
(`snapshots/_end`). Core clears an App's audit when the App is loaded, so the
audit starts with the task's load, as the runner's record does.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from pale_runner.screen import CLIENT as SCREEN_CLIENT, OPENED as SCREEN_OPENED
from pale_runner.world import ADVANCE, OK_STATUSES, PUBLISH, TRANSPORT_ERROR, instant

END = "_end"  # the snapshot taken when the run closed, whatever its status
AUDITED_INFRA = ("env.load_seed", "env.apply_event", ADVANCE, "env.reset")
ROUTER_CLIENT = "pale-router-receiver"  # how Messaging names itself to the receiving App


@dataclass
class Check:
    name: str
    problems: List[str] = field(default_factory=list)
    detail: str = ""

    @property
    def ok(self) -> bool:
        return not self.problems


def _lines(path: Path) -> List[Dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _same_instant(a: Any, b: Any) -> bool:
    try:
        return instant(a) == instant(b)
    except (ValueError, TypeError):
        return False


def _calls(talk: List[Dict[str, Any]], check: Check) -> List[Tuple[Dict[str, Any], Dict[str, Any]]]:
    """The agent's calls as (call, result) pairs, with the record's own order checked."""
    pairs: List[Tuple[Dict[str, Any], Dict[str, Any]]] = []
    waiting: Optional[Dict[str, Any]] = None
    for index, item in enumerate(talk):
        if item.get("seq") != index + 1:
            check.problems.append(f"entry {index + 1} has seq {item.get('seq')}")
        if item.get("role") == "tool_call":
            if waiting is not None:
                check.problems.append(f"call {waiting.get('seq')} ({waiting.get('tool')}) has no result")
            waiting = item
        elif item.get("role") == "tool_result":
            if waiting is None or waiting.get("tool") != item.get("tool"):
                check.problems.append(f"result {item.get('seq')} ({item.get('tool')}) follows no call of that tool")
            else:
                pairs.append((waiting, item))
            waiting = None
    if waiting is not None:
        check.problems.append(f"call {waiting.get('seq')} ({waiting.get('tool')}) has no result")
    check.detail = f"{len(talk)} entries, {len(pairs)} tool calls"
    return pairs


def _counts(summary: Dict[str, Any], pairs: List[Tuple[Dict[str, Any], Dict[str, Any]]]) -> Check:
    check = Check("run.json: each session's counts are the counts of the record")
    for session in summary.get("sessions", []):
        mine = [(c, r) for c, r in pairs if c.get("session") == session["session"]]
        committed = sum(1 for _, r in mine if r.get("app") and r["result"].get("status") == "committed"
                        and not r["result"].get("duplicate"))
        # And what the agent changed through a window of its screen: the requests its screen calls caused.
        committed += sum(1 for _, r in mine for request in r.get("caused") or [] if request.get("status") == "committed")
        refused = sum(1 for _, r in mine if r["result"].get("status") not in OK_STATUSES + (TRANSPORT_ERROR,))
        for key, counted in (("tool_calls", len(mine)), ("changes_committed", committed), ("calls_refused", refused)):
            if session.get(key) != counted:
                check.problems.append(f"{session['session']}: {key} is {session.get(key)}, the record has {counted}")
    check.detail = f"{len(summary.get('sessions', []))} sessions"
    return check


def _agent_side(app: str, pairs: List[Tuple[Dict[str, Any], Dict[str, Any]]], audit: List[Dict[str, Any]],
                whole: bool) -> Check:
    check = Check(f"{app}: the agent's calls in the record are the agent's calls in Core's audit")
    recorded = [(c, r) for c, r in pairs if r.get("app") == app]
    # What a page of the agent's screen asked for came through the Web Host and is checked apart (_screen_side).
    seen = [row for row in audit if row.get("actor") == "agent" and row.get("client_name") != SCREEN_CLIENT]
    position = 0
    matched = 0
    repeated = 0
    for call, result in recorded:
        status = result["result"].get("status")
        if result["result"].get("duplicate") is True:
            # A change sent again with a request_id Core has a receipt for: Core
            # answers with the first result, marked `duplicate`, and neither makes
            # the change again nor writes an audit entry (runtime/core/runtime.cjs).
            repeated += 1
            continue
        row = seen[position] if position < len(seen) else None
        if status == TRANSPORT_ERROR and (row is None or row.get("tool") != call.get("tool")):
            continue  # the App did not answer, and it did not log the call either
        if row is None:
            if whole:
                check.problems.append(f"call {call['seq']} ({call['tool']} -> {status}) is not in the audit")
            continue
        position += 1
        where = f"call {call['seq']} / audit {row.get('seq')}"
        if row.get("tool") != call.get("tool"):
            check.problems.append(f"{where}: the record has {call.get('tool')}, the audit has {row.get('tool')}")
            continue
        matched += 1
        if status != TRANSPORT_ERROR and (row.get("result") or {}).get("status") != status:
            check.problems.append(f"{where} ({call['tool']}): the record has status {status}, "
                                  f"the audit has {(row.get('result') or {}).get('status')}")
        if not _same_instant(row.get("virtual_time"), call.get("virtual_time")):
            check.problems.append(f"{where} ({call['tool']}): the record's time is {call.get('virtual_time')}, "
                                  f"the App's clock was {row.get('virtual_time')}")
        version = result["result"].get("version")
        if isinstance(version, dict) and row.get("after") != version:
            check.problems.append(f"{where} ({call['tool']}): the result gave version {version}, "
                                  f"the audit has {row.get('after')}")
    for row in seen[position:]:
        check.problems.append(f"audit {row.get('seq')}: {row.get('tool')} reached the App on the agent's "
                              "connection and is not in the record")
    check.detail = f"{matched} calls" + (f"; {repeated} sent again with a used request_id, answered from "
                                         "Core's receipt and not audited, as Core does" if repeated else "")
    return check


def _screen_side(app: str, pairs: List[Tuple[Dict[str, Any], Dict[str, Any]]], infra: List[Dict[str, Any]],
                 audit: List[Dict[str, Any]], whole: bool) -> Optional[Check]:
    """Every request the Web Host made in the App belongs to one screen call of
    the agent, or to one opening of the window by the runner, and each of
    those is in the audit as the record has it. None where the App had no
    window and the audit has no such request."""
    rows = {row.get("seq"): row for row in audit if row.get("client_name") == SCREEN_CLIENT}
    said: List[Tuple[str, Dict[str, Any]]] = []
    for call, result in pairs:
        if result.get("window") == app:
            said += [(f"call {call['seq']} ({call['tool']})", request) for request in result.get("caused") or []]
    for entry in infra:
        if entry.get("operation") == SCREEN_OPENED and entry.get("app") == app:
            said += [(f"the window's opening for {entry.get('for_session')}", request)
                     for request in entry.get("caused") or []]
    if not rows and not said:
        return None
    check = Check(f"{app}: what its window asked for is what the record's screen calls caused")
    taken: set = set()
    for where, request in said:
        seq = request.get("audit_seq")
        row = rows.get(seq)
        if row is None:
            if whole:
                check.problems.append(f"{where}: caused audit {seq} ({request.get('tool')}), which the audit does "
                                      "not have from a window")
            continue
        if seq in taken:
            check.problems.append(f"{where}: audit {seq} is in the record twice")
            continue
        taken.add(seq)
        if row.get("tool") != request.get("tool") or (row.get("result") or {}).get("status") != request.get("status"):
            check.problems.append(f"{where}: the record has {request.get('tool')} -> {request.get('status')}, the "
                                  f"audit has {row.get('tool')} -> {(row.get('result') or {}).get('status')}")
    for seq, row in rows.items():
        if seq not in taken:
            check.problems.append(f"audit {seq}: {row.get('tool')} reached the App from a window, and no screen call "
                                  "or opening in the record caused it")
    check.detail = f"{len(taken)} requests"
    return check


def _infra_side(app: str, infra: List[Dict[str, Any]], audit: List[Dict[str, Any]], whole: bool) -> Check:
    check = Check(f"{app}: the Infra operations in the record are the Infra operations in Core's audit")
    rows = [row for row in audit if row.get("actor") == "infra" and row.get("tool") in AUDITED_INFRA]
    # What Messaging had the App commit is matched by the id Messaging gave it.
    delivered = {r.get("event_id"): r for r in infra if r.get("operation") == PUBLISH
                 and (r.get("target") or {}).get("app_id") == app and r.get("status") == "committed"}
    recorded = [r for r in infra if r.get("app") == app and r.get("operation") in AUDITED_INFRA]
    # Core clears the audit when it loads: both accounts start with the last load.
    loads = [i for i, r in enumerate(recorded) if r["operation"] == "env.load_seed" and r.get("status") == "ready"]
    recorded = recorded[loads[-1]:] if loads else recorded
    position = 0
    matched = 0
    for row in rows:
        via_messaging = row.get("client_name") == ROUTER_CLIENT
        event_id = (row.get("input") or {}).get("event_id")
        where = f"audit {row.get('seq')} ({row.get('tool')})"
        if via_messaging:
            if row.get("decision") == "allow" and delivered.pop(event_id, None) is None:
                check.problems.append(f"{where}: Messaging delivered '{event_id}', which the record does not have")
            matched += 1
            continue
        mine = recorded[position] if position < len(recorded) else None
        if mine is not None and mine.get("status") == TRANSPORT_ERROR and mine["operation"] != row.get("tool"):
            position += 1
            mine = recorded[position] if position < len(recorded) else None
        if mine is None:
            check.problems.append(f"{where}: not in the record")
            continue
        position += 1
        if mine["operation"] != row.get("tool"):
            check.problems.append(f"{where}: the record has {mine['operation']} at this place")
            continue
        matched += 1
        status = (row.get("result") or {}).get("status")
        if mine.get("status") not in (status, TRANSPORT_ERROR):
            check.problems.append(f"{where}: the record has status {mine.get('status')}, the audit has {status}")
        if row.get("tool") == "env.apply_event" and mine.get("event_id") != event_id:
            check.problems.append(f"{where}: the record has event '{mine.get('event_id')}', the audit has '{event_id}'")
        if row.get("tool") == ADVANCE and row.get("decision") == "allow" \
                and not _same_instant((row.get("clock") or {}).get("to"), mine.get("to")):
            check.problems.append(f"{where}: the record advanced to {mine.get('to')}, "
                                  f"the audit to {(row.get('clock') or {}).get('to')}")
    if whole:
        for mine in recorded[position:]:
            if mine.get("status") != TRANSPORT_ERROR:
                check.problems.append(f"{mine['operation']} ({mine.get('status')}) is in the record and not in the audit")
        for event_id in delivered:
            check.problems.append(f"the record has a message committed as '{event_id}', which the audit does not have")
    check.detail = f"{matched} operations"
    return check


def _audit_itself(app: str, audit: List[Dict[str, Any]]) -> Check:
    check = Check(f"{app}: Core's audit is unbroken and has no caller but the runner and Messaging")
    for index, row in enumerate(audit):
        if row.get("seq") != index + 1:
            check.problems.append(f"entry {index + 1} has seq {row.get('seq')}")
        if row.get("actor") not in ("agent", "infra"):
            check.problems.append(f"audit {row.get('seq')}: unknown actor {row.get('actor')!r}")
        if row.get("actor") == "infra" and row.get("tool") not in AUDITED_INFRA:
            check.problems.append(f"audit {row.get('seq')}: {row.get('tool')} on the Infra connection is not an "
                                  "operation the runner makes")
    if audit and audit[0].get("tool") != "env.load_seed":
        check.problems.append(f"the audit starts with {audit[0].get('tool')}, not with the task's load")
    check.detail = f"{len(audit)} entries"
    return check


def _clocks(run: Path, summary: Dict[str, Any], end: Dict[str, Dict[str, Any]]) -> Check:
    check = Check("clocks: every App stood at each session's time, and at the end where run.json says")
    seen = 0
    for session in summary.get("sessions", []):
        for app in summary.get("apps", []):
            path = run / "snapshots" / session["session"] / f"{app}.json"
            if not path.exists():
                continue  # a session that did not finish leaves no snapshot; run.json says so
            seen += 1
            clock = json.loads(path.read_text(encoding="utf-8"))["snapshot"]["virtual_now"]
            # A session ends at its own time, or later when the agent let time pass in it.
            at = session.get("ended_at") or session["at"]
            if not _same_instant(clock, at):
                check.problems.append(f"{session['session']}: {app} is at {clock}, the session is at {at}")
    for app, state in end.items():
        said = (summary.get("clocks_at_end") or {}).get(app)
        if said is not None and not _same_instant(said, state["virtual_now"]):
            check.problems.append(f"{app}: run.json says it ended at {said}, its last snapshot says {state['virtual_now']}")
    check.detail = f"{seen} snapshots"
    return check


def verify(run_dir: Any) -> List[Check]:
    run = Path(run_dir)
    summary = json.loads((run / "run.json").read_text(encoding="utf-8"))
    talk = _lines(run / "conversation.jsonl")
    infra = _lines(run / "infra.jsonl")

    order = Check("the record is whole: entries in order, a result for every call, no file cut short")
    pairs = _calls(talk, order)
    for name, said in (summary.get("record") or {}).items():
        have = len(_lines(run / name))
        if have != said:
            order.problems.append(f"{name} has {have} entries, run.json says {said} were written")
    checks = [order, _counts(summary, pairs)]

    end: Dict[str, Dict[str, Any]] = {}
    for app in summary.get("apps", []):
        path = run / "snapshots" / END / f"{app}.json"
        whole = path.exists()
        if not whole:
            # A record made before the closing snapshot existed, or an App that
            # could not be read at the end: the last session's snapshot covers
            # the run up to that session.
            done = [s["session"] for s in summary.get("sessions", [])
                    if (run / "snapshots" / s["session"] / f"{app}.json").exists()]
            if not done:
                checks.append(Check(f"{app}: Core's audit", [f"no snapshot of {app} holds an audit to check against"]))
                continue
            path = run / "snapshots" / done[-1] / f"{app}.json"
        state = json.loads(path.read_text(encoding="utf-8"))["snapshot"]
        audit = state.get("audit") or []
        if whole:
            end[app] = state
        checks.append(_audit_itself(app, audit))
        agent = _agent_side(app, pairs, audit, whole)
        ours = _infra_side(app, infra, audit, whole)
        if not whole:
            for check in (agent, ours):
                check.detail += f"; audit only up to {path.parent.name}, later entries of the record are unchecked"
        checks += [agent, ours]
        seen_on_screen = _screen_side(app, pairs, infra, audit, whole)
        if seen_on_screen is not None:
            checks.append(seen_on_screen)
    checks.append(_clocks(run, summary, end))
    return checks


def render(run_dir: Any) -> Tuple[str, bool]:
    checks = verify(run_dir)
    out = [f"Record: {run_dir}"]
    for check in checks:
        out.append(f"  {'ok  ' if check.ok else 'FAIL'} {check.name}" + (f" ({check.detail})" if check.detail else ""))
        out += [f"         {problem}" for problem in check.problems]
    failed = sum(len(check.problems) for check in checks)
    out.append("VERIFIED: the record and Core's audit agree." if not failed
               else f"NOT VERIFIED: {failed} problem(s). This record must not be graded.")
    return "\n".join(out), not failed
