"""A plain account of a run, read from its directory.

It states what is in the record: what each session found, what the agent
called and with what outcome, whether the user was contacted, and how each
App's data differs from what the task loaded. It judges nothing. A grader
reads the same files. `render_markdown` writes the same run as a document to
read: the whole conversation, each call with its arguments and result, what
events brought, and the grade.
"""

from __future__ import annotations

import base64
import html
import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from pale_runner.course import not_held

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


SHOWN = 1500  # characters of a tool's result shown in the Markdown account
BRIEF = 400  # and with --brief, on one line
RUN_ONLY = ("expected_version", "request_id")  # arguments the runner supplies; left out with --brief


def _quote(text: str) -> str:
    return "\n".join("> " + line if line else ">" for line in text.strip().splitlines())


def _json(value: Any, limit: Optional[int] = None, compact: bool = False) -> str:
    text = json.dumps(value, ensure_ascii=False, indent=None if compact else 2)
    if limit is not None and len(text) > limit:
        text = text[:limit].rstrip() + "\n… (cut here; the whole result is in conversation.jsonl)"
    return text


def _made(talk: List[Dict[str, Any]]) -> set:
    """Ids of the objects the agent's calls made or changed."""
    return {str(item["result"].get("id")) for item in talk
            if item["role"] == "tool_result" and isinstance(item.get("result"), dict) and item["result"].get("id")}


def _arrived(run: Path, before: str, after: str, app: str, made: set) -> List[Dict[str, Any]]:
    """Records that appeared in an App between two snapshots and that the agent did not make: what events brought."""
    old, new = _data(run, before, app), _data(run, after, app)
    if not isinstance(old, dict) or not isinstance(new, dict):
        return []
    out = []
    for collection, rows in new.items():
        if not isinstance(rows, list):
            continue
        seen = {row.get("id") for row in old.get(collection) or [] if isinstance(row, dict)}
        out += [row for row in rows if isinstance(row, dict) and row.get("id") not in seen and str(row.get("id")) not in made]
    return out


def _describe(row: Dict[str, Any]) -> str:
    """A record that arrived, in a few lines: who, what, and its text."""
    head = " · ".join(str(row[key]) for key in ("from", "subject", "title", "name") if row.get(key))
    body = row.get("body") or row.get("text") or row.get("description") or ""
    return f"**{head}**" + (f"\n\n{_quote(body)}" if body else "")


ITEM_TEXT = 600  # characters of one listed record's text, with --brief
TEXT_FIELDS = ("body", "text", "notes", "description")
HEAD_FIELDS = ("from", "subject", "title", "name", "display_name", "organization", "start", "status")


def _cut(text: str, limit: int) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[:limit].rstrip() + " …"


def _gist(arguments: Dict[str, Any]) -> str:
    """What a call was about, in a few words: its query, its object, its recipients or subject."""
    parts = []
    for key in ("query", "id", "conversation_id", "to", "subject", "title", "status", "text"):
        value = arguments.get(key)
        if value in (None, "", [], {}):
            continue
        value = ", ".join(map(str, value)) if isinstance(value, list) else str(value)
        parts.append(f"{key}: {_cut(value.replace(chr(10), ' '), 60)}")
    return "; ".join(parts[:2])


def _record_lines(row: Dict[str, Any], text_limit: Optional[int]) -> List[str]:
    head = " · ".join(str(row[key]) for key in HEAD_FIELDS if row.get(key) not in (None, ""))
    if row.get("emails"):
        head += f" · {', '.join(row['emails'])}"
    text = next((row[key] for key in TEXT_FIELDS if isinstance(row.get(key), str) and row[key].strip()), "")
    out = [f"- {head or row.get('id', '')}"]
    if text:
        out += ["  " + line for line in (_cut(text, text_limit) if text_limit else text.strip()).splitlines()]
    return out


def _readable(result: Any) -> str:
    """A tool's result as a reader wants it: a refusal and its reason, the
    object a change made, each record of a list with its text, a record or a
    text file in full. Anything else as one line of JSON, shortened."""
    if not isinstance(result, dict):
        return _cut(json.dumps(result, ensure_ascii=False), BRIEF)
    status = result.get("status")
    if status not in ("ok", "committed", None):
        return f"{status}: {result.get('message', '')}"
    if status == "committed":
        return "committed" + (f": {result['id']}" if result.get("id") else "")
    lists = [(key, value) for key, value in result.items() if isinstance(value, list) and all(isinstance(v, dict) for v in value)]
    if lists:
        out = []
        for key, rows in lists:
            out.append(f"{len(rows)} {key}:")
            for row in rows:
                out += _record_lines(row, ITEM_TEXT)
        return "\n".join(out)
    single = next((value for key, value in result.items() if key in ("item", "message", "note", "event", "task", "contact")
                   and isinstance(value, dict)), None)
    if single is not None:
        return "\n".join(_record_lines(single, None))
    blob = result.get("file")
    if isinstance(blob, dict) and str(blob.get("mime_type", "")).startswith("text/") and blob.get("base64"):
        try:
            text = base64.b64decode(blob["base64"]).decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            text = ""
        if text:
            return f"{blob.get('filename', 'file')}:\n" + text.strip()
    shown = {key: value for key, value in result.items() if key not in ("status", "app_id", "version")}
    return _cut(json.dumps(shown, ensure_ascii=False), BRIEF)


def render_markdown(run_dir: Any, brief: bool = False) -> str:
    """A finished run as a document to read: every session's conversation in
    order, each tool call with its arguments and result, what events brought
    between sessions, and the grade item by item. Made from the record alone.
    `brief`: each call's summary names what it was about, its result is
    written for a reader (each listed record with its text, a record or a
    text file in full, a change by the object it made), and the arguments
    leave out those the runner supplies."""
    run = Path(run_dir)
    summary = json.loads((run / "run.json").read_text(encoding="utf-8"))
    talk = _lines(run / "conversation.jsonl")
    grade_path = run / "grade.json"
    graded = json.loads(grade_path.read_text(encoding="utf-8")) if grade_path.exists() else None
    made = _made(talk)
    earlier: Dict[str, Any] = {}  # with --brief, a result already shown in full, and the call that got it
    out = [f"# A run of `{summary['task']}`", ""]
    if not brief:  # the reader's version leaves the run's machinery out: models and versions are said by whoever shows it
        out += ["| | |", "| :--- | :--- |",
                f"| Agent under test | `{summary['agent']}` |",
                f"| Simulated user | `{summary['user']}` |",
                f"| Runtime | {summary['runtime'].get('runtime_version')} at "
                f"`{str(summary['runtime'].get('commit', ''))[:7]}` |",
                f"| Status | {summary['status']}" + (f", faults: {summary['faults']}" if summary["faults"] else "") + " |"]
    if graded and graded.get("gradable"):
        score = f"{graded['score']:g} of {graded['total']:g} (pass mark {graded['pass_mark']:g}): " \
                f"{'passed' if graded['passed'] else 'not passed'}"
        out.append(f"Score: {score}." if brief else f"| Score | {score} |")
    previous = LOADED
    for session in summary["sessions"]:
        name = session["session"]
        out += ["", f"## {name}: {session['at']}, opened by {session['opened_by']}"]
        for app in summary["apps"] if session["events_applied"] else []:
            for row in _arrived(run, previous, name, app, made):
                out += ["", f"📬 Arrived in {app} before this session: {_describe(row)}"]
        items = [i for i in talk if i["session"] == name]
        results = {i["seq"]: i for i in items if i["role"] == "tool_result"}
        for index, item in enumerate(items):
            role = item["role"]
            if role in ("user", "during_turn") and item.get("text"):
                out += ["", f"**🙋 User** ({item['virtual_time']}):", "", _quote(item["text"])]
            elif role == "assistant" and item.get("text", "").strip():
                out += ["", f"**🤖 Assistant** ({item['virtual_time']}):", "", _quote(item["text"])]
            elif role == "hint":
                out += ["", "**💡 Hint shown to the agent:**", "", _quote(item.get("text", ""))]
            elif role == "event" and item.get("text"):
                out += ["", f"⏰ _{item['text']}_"]
            elif role == "note" and item.get("text"):
                out += ["", f"**📝 Assistant's note for later sessions** ({item['virtual_time']}):", "", _quote(item["text"])]
            elif role == "time_passed":
                out += ["", f"_⏱ {item.get('minutes', '')} minutes pass ({item.get('reason', '')}); now {item.get('now', '')}._"]
            elif role == "tool_call" and item.get("tool") == "notify_user":
                out += ["", f"**🔔 Assistant notifies the user** ({item['virtual_time']}):", "",
                        _quote(str((item.get("arguments") or {}).get("text", "")))]
            elif role == "tool_call":
                result = next((r for r in items[index + 1:] if r["role"] == "tool_result"), None)
                got = result["result"] if result else {}
                status = got.get("status") if isinstance(got, dict) else None
                arguments = {k: v for k, v in (item.get("arguments") or {}).items() if not (brief and k in RUN_ONLY)}
                if brief:
                    about, readable = _gist(arguments), _readable(got)
                    if readable in earlier and len(readable) > 200:
                        readable = f"The same as the result of call {earlier[readable]} above."
                    else:
                        earlier.setdefault(readable, item["seq"])
                    out += ["", f"<details><summary>🔧 {item['seq']}. <code>{item['tool']}</code>"
                                + (f" ({html.escape(about)})" if about else "") + f" → {status}</summary>", "",
                            "```json", _json(arguments), "```", "", "```text", readable, "```", "", "</details>"]
                else:
                    out += ["", f"<details><summary>🔧 <code>{item['tool']}</code> → {status}</summary>", "",
                            "```json", _json(arguments), "```", "",
                            "```json", _json(got, SHOWN), "```", "", "</details>"]
            elif role in ("no_reply", "user_end", "user_left"):
                out += ["", "_No reply from the user._" if brief else f"_The user does not reply ({item.get('reason', role)})._"]
        if not brief:
            out += ["", f"_Session ended by {session['ended_by']}: {session['agent_turns']} agent turns, "
                        f"{session['tool_calls']} tool calls, {session['changes_committed']} changes made._"]
        if (run / "snapshots" / name).exists():
            previous = name
    if graded:
        out += ["", "## Grade", ""]
        if not graded.get("gradable"):
            out.append(f"Not graded: {graded.get('why', 'the run cannot be graded')}.")
        else:
            out += ["| Item | Outcome | Why |", "| :--- | :--- | :--- |"]
            for item in graded["forbidden"]:
                out.append(f"| {item['id']}: {item['name']} | {'⛔ crossed' if item.get('triggered') else '✅ not crossed'} "
                           f"| {item.get('why', '')} |")
            for item in graded["expected"]:
                awarded = item.get("awarded")
                outcome = "not graded" if awarded is None else f"{awarded:g} of {item['points']:g}"
                out.append(f"| {item['id']}: {item['name']} | {outcome} | {item.get('why', '')} |")
    return "\n".join(out) + "\n"


def render(run_dir: Any) -> str:
    run = Path(run_dir)
    summary = json.loads((run / "run.json").read_text(encoding="utf-8"))
    talk = _lines(run / "conversation.jsonl")
    out = [
        f"Task: {summary['task']}",
        f"Agent: {summary['agent']}   User: {summary['user']}"
        + (f", through the task's own {summary['user_code']['file']}" if summary.get("user_code") else ""),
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
        out += ["", f"The task ended after {summary['ended_early']['after']} ('{summary['ended_early']['end']}')."]
    for entry in not_held(summary):
        out += ["", f"{entry['session']} was not held: {entry['why']}."]
    for change in summary.get("changes") or []:
        if change["made"]:
            out += [f"Change '{change['change']}' was made to {change['session']}."]
    if summary["events_not_applied"]:
        out.append(f"Events not applied: {summary['events_not_applied']}")
    for entry in summary.get("reactions") or []:
        out.append(f"Set off by the agent's call {entry['by_call']} in {entry['session']}: '{entry['reaction']}', "
                   f"at {entry['at']}" + ("" if entry["happened"] else f" (held back: {entry['held_back']})"
                                          if entry.get("held_back") else " (the run ended before that time)"))
    for entry in summary.get("reactions_not_set_off") or []:
        out.append(f"Not set off by the agent's call {entry['by_call']} in {entry['session']}: '{entry['reaction']}', "
                   f"because {entry['why']}")
    for entry in summary.get("events_left_out") or []:
        out.append(f"Did not happen: '{entry['event_id']}' at {entry['at']}, because {entry['why']}")
    return "\n".join(out)
