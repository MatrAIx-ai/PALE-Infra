"""Where a run ended, as one file: every App's last state and what was said.

A verifier may grade a run from where it ended and nothing else. The public
project's LifePack example does: its `tests/test_outcomes.cjs` reads the file
its adapter writes with `pale-task.cjs snapshot`. `pale-run state` writes that
file from a record of this runner, so that such a verifier grades a run made
here as it stands, in whatever language it is written.

What the file holds:

- `apps`: for each App, its snapshot as Core gave it when the run closed: its
  data, its clock, its receipts and Core's audit of the calls made to it.
- `chat.messages`: what the user and the agent said to each other, in order,
  each with its session and simulated time. A message the agent sent with
  `notify_user` while the user was away is one of them, marked
  `how: notify`; a line the user wrote while the agent was at work,
  `how: during_turn`.
- `session`: the last session that ran, and all that ran, in order;
  `sessions`: each of them with when it opened, who opened it and when it
  ended, and among them, with `at: null`, each session that was left out
  (course.py).
- `tool_calls`: every call the agent made, in order, whatever came of it: a
  read, a change, a call an App or Core refused, one that reached no App.
  Each has its session, its simulated time, the tool, the arguments as they
  were sent (the `request_id` of a change among them, which Core's receipts
  and audit carry too), and the whole result. A verifier that must know what
  the agent read, or that it tried what it was refused, reads it here.
- `delivered`: the events applied to the Apps, in order: those of the
  timeline, those a call of the agent set off, those the task's event script
  made.

- `skipped`: the events of the timeline the App refused and the task let it
  refuse (`if_rejected: skip`), each with the App's reason. They did not
  happen; a verifier reads here which world the agent was in.

`seq` orders messages and calls among each other: it is the entry's number
in the record's conversation.

What it does not hold, and a record does: time that passed inside a session,
what the agent's model was sent, and what the simulated user's side noted of
each message. A check that needs those reads the record (docs/grading.md).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

from pale_runner.grading import Said, Record, _lines

# 0.2 adds `sessions`, `tool_calls`, `delivered` and `seq`. 0.3: a chat message's `id` is the public adapter's
# (`<session>-open`, `<session>-a<n>`, `<session>-u<n>`), the notice that opened a session the user did not
# open is in the chat with the role `system`, and `session` has the last session's `at`: a verifier written
# for the adapter finds a session's opening and its time as it does there.
SCHEMA = "pale.state/0.3"
END = "_end"  # snapshots/_end/: each App as it was when the run closed


class StateError(Exception):
    """The record has no end to write out."""


def state(run_dir: Any) -> Dict[str, Any]:
    """The run's end as a verifier that grades from a state snapshot takes it."""
    run = Path(run_dir)
    if not (run / "run.json").is_file():
        raise StateError(f"{run}: not a run's directory (no run.json)")
    record = Record(run)
    ended = run / "snapshots" / END
    apps = {path.stem: json.loads(path.read_text(encoding="utf-8"))["snapshot"]
            for path in sorted(ended.glob("*.json"))} if ended.is_dir() else {}
    if not apps:
        raise StateError(f"{run}: the run kept no state of the Apps at its end (snapshots/{END}/); it did not "
                         f"get as far as closing: {record.summary.get('status')}")
    held = [session for session in record.summary.get("sessions") or [] if session.get("ended_by")]
    opened = [session["session"] for session in held]
    return {"schema": SCHEMA, "task_id": Path(str(record.summary.get("task") or "")).name,
            "session": {"id": opened[-1] if opened else None, "at": held[-1].get("at") if held else None,
                        "opened": opened},
            "sessions": sessions(record.summary),
            "chat": {"messages": messages(record)}, "tool_calls": tool_calls(record),
            "delivered": delivered(run),
            # Events the App refused and the task let it refuse (`if_rejected: skip`): not delivered.
            "skipped": [{"id": event["event_id"], "app": event["app"], "at": event["at"], "status": event["status"],
                         "reason": event.get("why") or "", "session": event.get("during")}
                        for event in record.summary.get("events_skipped") or []],
            "apps": apps}


def sessions(summary: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The sessions that ran, in order, and those left out where each would have come."""
    left = [entry for entry in summary.get("optional_sessions") or [] if not entry["held"]]

    def after(name: Any) -> List[Dict[str, Any]]:
        return [{"id": entry["session"], "at": None, "opened_by": None, "ended_at": None}
                for entry in left if entry["after"] == name]

    out = after(None)
    for session in summary.get("sessions") or []:
        if session.get("ended_by"):
            out.append({"id": session["session"], "at": session.get("at"), "opened_by": session.get("opened_by"),
                        "ended_at": session.get("ended_at") or session.get("at")})
            out += after(session["session"])
    return out


def messages(record: Record) -> List[Dict[str, Any]]:
    """What the user and the agent said to each other, in order, and the
    notice that opened each session the user did not open (`system`).

    The ids are the public adapter's, which its verifiers go by: a session's
    opening is `<session>-open`, the agent's n-th message in it
    `<session>-a<n>`, and what the user wrote after that message
    `<session>-u<n>`."""
    notices = [("system", Said(entry["seq"], entry["session"], entry["virtual_time"], entry.get("text") or "", "chat"))
               for entry in record.entries() if entry.get("role") == "event"]
    said = sorted([("user", item) for item in record.from_user()] + [("assistant", item) for item in record.to_user()]
                  + notices, key=lambda pair: pair[1].seq)
    out: List[Dict[str, Any]] = []
    begun: Dict[str, int] = {}  # session -> messages of the agent so far; a session is in it once it is open
    taken: set = set()
    for role, item in said:
        first = item.session not in begun
        count = begun.setdefault(item.session, 0)
        if role == "assistant":
            count = begun[item.session] = count + 1
        ident = f"{item.session}-open" if first and role != "assistant" else \
            f"{item.session}-{'a' if role == 'assistant' else 'u'}{max(count, 1)}"
        while ident in taken:
            ident += "b"  # a second line of the user after the same message
        taken.add(ident)
        out.append({"id": ident, "seq": item.seq, "session": item.session, "at": item.at, "role": role,
                    "text": item.text, **({} if item.how == "chat" else {"how": item.how})})
    return out


def tool_calls(record: Record) -> List[Dict[str, Any]]:
    """Every call the agent made, with what came back."""
    return [{"seq": call.seq, "session": call.session, "at": call.at, "tool": call.tool, "app": call.app,
             "arguments": call.arguments, "result": call.result,
             # A call of a screen tool: the App whose window it was made in, and the requests it caused there.
             **({"window": call.window, "caused": list(call.caused)} if call.window is not None else {})}
            for call in record.calls()]


def delivered(run_dir: Any) -> List[Dict[str, Any]]:
    """The events applied to the Apps, as the runner logged each when it was
    applied (infra.jsonl). `session` is the session it was applied for: the
    one whose opening it came before, or the one it happened in. A message
    another App published through Messaging is not an event applied and is
    not here; infra.jsonl has it."""
    run = Path(run_dir)
    # The session is the one whose `events_applied` has the event in run.json; the log's own note of
    # it stands in for a record made before a session's events could be applied at an earlier barrier.
    held: Dict[str, str] = {}
    known: Dict[str, str] = {}
    if (run / "run.json").is_file():
        record = json.loads((run / "run.json").read_text(encoding="utf-8"))
        for session in record.get("sessions") or []:
            held.update({ident: session["session"] for ident in session.get("events_applied") or []})
        # An event the task knows by another name than the App's (the `id` its script returned it with, or
        # the timeline gives it) is listed by that name, as the script was told it; `event_id` is the App's.
        known = record.get("events_known_as") or {}
    return [{"id": known.get(entry["event_id"], entry["event_id"]), "app": entry.get("app"), "at": entry.get("at"),
             "session": held.get(entry["event_id"], entry.get("for_session")),
             **({"event_id": entry["event_id"]} if entry["event_id"] in known else {})}
            for entry in _lines(run / "infra.jsonl")
            if entry.get("operation") == "env.apply_event" and entry.get("event_id")
            and entry.get("status") == "committed"]


def write_state(run_dir: Any, out: Any) -> Dict[str, Any]:
    made = state(run_dir)
    target = Path(out)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(made, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8")
    return made
