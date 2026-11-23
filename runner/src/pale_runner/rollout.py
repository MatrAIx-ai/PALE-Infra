"""Runs written out as rollouts: one line per run, for analysis and training.

A run's record is kept in this runner's own files. `export` reads the records
of runs and writes each as one JSON object in a form other tools read:

- `sessions[].messages`: the session as chat messages with tool calls, in the
  common form (`system`, `user`, `assistant` with `tool_calls`, `tool`). It is
  made from the record of what was said and done, so it exists for every run
  and does not depend on how an agent phrased its requests to its model.
- `sessions[].tools`: the tools the agent had, as function definitions.
- `grade`: the score, whether the run passed, and each rubric item's outcome
  by its id.
- `requests`, on request: each thing the agent sent to its model and what
  came back, exactly (`model.jsonl`). This is the model's real input, with
  the agent's memory of earlier sessions and with long results cut as the
  model saw them.

What is left out, and why:

- Nothing is read from the task's directory. The rubric's wording, the
  reference solution and the user's hidden facts are not in a run's record
  and so cannot reach a rollout. A rubric item appears by its id only.
- A hinted run holds the hint, which says how to solve the task. Hinted runs
  are left out unless asked for, and are marked.
- A replayed solution is the author's answer played back, not a model's run.
  Replays are left out unless asked for, and are marked.
- A run that is not clean (it did not complete, the equipment failed, or the
  record does not agree with Core's audit) is left out unless asked for.

The messages differ from the model's real input in three ways, all of which
`requests` does not share. Arguments the harness filled in for the model are
removed from a call, since the model did not write them. A result is given
whole, where the model was shown a long one cut. And the agent's memory of
earlier sessions is not repeated in a later session's messages: the sessions
are given in order and `memory` says what the agent was shown of them: all
of them (`full`), what was said (`transcripts`) or nothing (`none`). A memory
that selects or writes notes (`memory_setup`) shows something different in
every turn; what it showed is in `requests`, and in the run's `memory.jsonl`.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence

from pale_runner.agent import NOTIFY_TOOL
from pale_runner.batch import run_row
from pale_runner.grading import GRADE
from pale_runner.hint import ROLE as HINT_ROLE
from pale_runner.reference import REPLAY

SCHEMA = "pale.rollout/0.1"
PLATFORM = "platform"  # the `name` of a message that neither the user nor the agent wrote


def _read(path: Path) -> List[Dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def runs_under(out: Any) -> List[Path]:
    """The run directories under `out`: `out` itself when it is a run, else
    every directory below it that holds a `run.json`."""
    out = Path(out)
    if (out / "run.json").exists():
        return [out]
    return sorted(path.parent for path in out.rglob("run.json"))


def _function(tool: Dict[str, Any]) -> Dict[str, Any]:
    return {"type": "function", "function": {
        "name": tool["name"], "description": tool.get("description", ""),
        "parameters": tool.get("inputSchema") or {"type": "object", "properties": {}}}}


def messages(items: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """One session's entries of `conversation.jsonl` as chat messages.

    Entries the agent was never shown (that the user left, that a turn was
    stopped) are not messages; `ended_by` of the session says how it ended.
    """
    out: List[Dict[str, Any]] = []
    reply_shown = None
    call = ""  # the id of the call the next result answers
    for item in items:
        role = item["role"]
        if role == "user":
            if item["text"] == reply_shown:
                reply_shown = None  # already there, as the reply inside notify_user's result
                continue
            out.append({"role": "user", "content": item["text"]})
        elif role in ("assistant", "note"):
            # A note is the text that ended a turn nobody was there to read.
            out.append({"role": "assistant", "content": item["text"],
                        **({"delivered": False} if role == "note" else {})})
        elif role == "tool_call":
            filled = item.get("filled_by_harness") or []
            arguments = {key: value for key, value in item["arguments"].items() if key not in filled}
            call = f"call_{item['seq']}"
            out.append({"role": "assistant", "content": None, "tool_calls": [{
                "id": call, "type": "function",
                "function": {"name": item["tool"], "arguments": json.dumps(arguments, ensure_ascii=False)}}]})
        elif role == "tool_result":
            hidden = item.get("hidden_from_agent") or []
            result = {key: value for key, value in item["result"].items() if key not in hidden}
            out.append({"role": "tool", "tool_call_id": call,
                        "content": json.dumps(result, ensure_ascii=False)})
            reply_shown = item["result"].get("reply") if item.get("tool") == NOTIFY_TOOL else None
        elif role in ("event", HINT_ROLE):
            out.append({"role": "user", "name": PLATFORM, "content": f"{role}: {item['text']}"})
        elif role == "no_reply":
            out.append({"role": "user", "name": PLATFORM, "content": "(no reply)"})
    return out


def _grade(run: Path) -> Optional[Dict[str, Any]]:
    path = run / GRADE
    if not path.exists():
        return None
    graded = json.loads(path.read_text(encoding="utf-8"))
    if not graded.get("gradable"):
        return None
    return {
        **{key: graded.get(key) for key in ("score", "total", "percent", "passed", "pass_mark",
                                            "rubric_sha256", "judge", "judge_votes")},
        "forbidden": {item["id"]: item.get("triggered") for item in graded.get("forbidden", [])},
        "expected": {item["id"]: {"points": item.get("points"), "awarded": item.get("awarded")}
                     for item in graded.get("expected", [])},
        "not_graded": graded.get("not_graded") or [],
    }


def rollout(run: Any, requests: bool = False) -> Dict[str, Any]:
    """One run's record as a rollout."""
    run = Path(run)
    summary = json.loads((run / "run.json").read_text(encoding="utf-8"))
    row = run_row(run)
    talk = _read(run / "conversation.jsonl")
    asked = _read(run / "model.jsonl")
    # An entry of model.jsonl names its tools only when they changed.
    tools: Dict[str, Dict[str, Dict[str, Any]]] = {}
    system: Dict[str, str] = {}
    current: List[Dict[str, Any]] = []
    for entry in asked:
        current = entry.get("tools", current) or []
        mine = tools.setdefault(entry["session"], {})
        for tool in current:
            mine.setdefault(tool["name"], _function(tool))
        if isinstance(entry.get("system"), str):
            system.setdefault(entry["session"], entry["system"])
    sessions = []
    for session in summary.get("sessions", []):
        name = session["session"]
        said = messages([item for item in talk if item.get("session") == name])
        lead = [{"role": "system", "content": system[name]}] if name in system else []
        sessions.append({
            "session": name, "at": session.get("at"), "opened_by": session.get("opened_by"),
            "ended_by": session.get("ended_by"), "tools": list(tools.get(name, {}).values()),
            "messages": lead + said,
        })
    out: Dict[str, Any] = {
        "schema": SCHEMA, "run": str(run), "task": Path(str(summary.get("task"))).name,
        "agent": summary.get("agent"), "user": summary.get("user"),
        "runtime": (summary.get("runtime") or {}).get("commit"), "apps": summary.get("apps", []),
        "memory": (summary.get("options") or {}).get("memory"),
        "memory_setup": (summary.get("options") or {}).get("memory_setup"), "seed": (summary.get("options") or {}).get("seed"),
        "status": summary.get("status"), "clean": row["clean"], "hinted": row["hinted"],
        "replay": (run / REPLAY).exists(), "model_input_recorded": bool(asked),
        "grade": _grade(run), "usage": row["usage"],
        # Conversations from before the task, which the agent had in its memory
        # unless its memory keeps none (`memory`).
        "past": [{"id": past["id"], "at": past["at"],
                  "messages": [{"role": m["role"], "content": m["text"]} for m in past["messages"]]}
                 for past in summary.get("past") or []],
        "sessions": sessions,
    }
    if not row["clean"]:
        out["why_not_clean"] = row.get("why_not_clean")
    if requests:
        out["requests"] = asked
    return out


def export(outs: Iterable[Any], target: Any, hinted: bool = False, replays: bool = False, not_clean: bool = False,
           passed: bool = False, min_percent: Optional[float] = None, requests: bool = False) -> Dict[str, Any]:
    """Write the runs under each of `outs` to `target`, one rollout a line.
    Returns what was written and what was left out, with the reason."""
    written: List[str] = []
    left_out: List[Dict[str, str]] = []
    target = Path(target)
    seen = set()
    with target.open("w", encoding="utf-8") as handle:
        for out in outs:
            for run in runs_under(out):
                if run.resolve() in seen:
                    continue
                seen.add(run.resolve())
                one = rollout(run, requests=requests)
                grade = one["grade"]
                why = (
                    "not clean: " + str(one.get("why_not_clean")) if not one["clean"] and not not_clean else
                    "hinted" if one["hinted"] and not hinted else
                    "a replayed solution" if one["replay"] and not replays else
                    "not graded in full" if (passed or min_percent is not None)
                    and (grade is None or grade["percent"] is None) else
                    "did not pass" if passed and not grade["passed"] else
                    f"below {min_percent:g}%" if min_percent is not None and grade["percent"] < min_percent else "")
                if why:
                    left_out.append({"run": str(run), "why": why})
                    continue
                handle.write(json.dumps(one, ensure_ascii=False) + "\n")
                written.append(str(run))
    return {"schema": "pale.export/0.1", "file": str(target), "written": written, "left_out": left_out}


def render(result: Dict[str, Any]) -> str:
    out = [f"{len(result['written'])} rollout(s) written to {result['file']}"]
    reasons: Dict[str, int] = {}
    for row in result["left_out"]:
        key = row["why"].split(":")[0]
        reasons[key] = reasons.get(key, 0) + 1
    out += [f"  left out, {why}: {count}" for why, count in sorted(reasons.items())]
    return "\n".join(out)
