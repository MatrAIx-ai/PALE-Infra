"""After a run: a record of what happened, and a review of the user's turns.

The checks inside a turn are the ones code can make. Whether the user told
the agent too much, held something back, made something up or left too early
is a judgment, and it is made here, after the run, by a model that is shown
the whole scenario and the whole conversation. Use a different model from the
one that played the user.

The review sorts each user turn into one of four verdicts. The split follows
the user-simulator review in tau2-bench: what matters is whether a slip made
the agent's job easier (`helped`), harder (`hindered`), or neither (`minor`).

A reviewer's opinion of whether a message "sounds human" is recorded but is a
weak signal: model judges are known to rate simulated users as more human
than people do. It is not a measurement of human-likeness.
"""

from __future__ import annotations

import json
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from pale_user.interfaces import RESULT_END, RESULT_MESSAGE, RESULT_SILENCE, TurnResult
from pale_user.llm import LLM, LLMError, complete_json
from pale_user.schema import PATIENCE_LEAVE, PATIENCE_LIMITS, UserTask

RUN_SCHEMA = "pale.user.run/0.1"
REVIEW_SCHEMA = "pale.user.review/0.1"

VERDICT_OK = "ok"
VERDICT_MINOR = "minor"
VERDICT_HELPED = "helped"
VERDICT_HINDERED = "hindered"
VERDICTS = (VERDICT_OK, VERDICT_MINOR, VERDICT_HELPED, VERDICT_HINDERED)

TAGS = (
    "invented_information",
    "volunteered_information",
    "withheld_information",
    "contradicts_scenario",
    "wrong_permission",
    "missed_planned_request",
    "left_too_early",
    "stayed_too_long",
    "unrealistic_ignorance",
    "assistant_like",
    "stiff_wording",
    "out_of_character",
    "other",
)
HUMAN = ("yes", "mostly", "no")


# --------------------------------------------------------------------------
# Run record: one JSON line per opening and per turn
# --------------------------------------------------------------------------


def _wall_text(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def wall_time() -> str:
    """The real time, in the form Core writes it in its own audit records."""
    return _wall_text(datetime.now(timezone.utc))


def record_opening(
    path: Any, session: str, opening: Optional[str], player: str, virtual_time: Optional[str] = None,
    chosen: Optional[Dict[str, Any]] = None, seen: Optional[List[Dict[str, Any]]] = None,
) -> None:
    """`virtual_time` is the moment on the task's simulated timeline;
    `wall_time` is when the call really ran. They are kept apart.

    `seen` is what the user had seen in their own Apps as the session started
    (`SimState.seen`): what arrived for them, and what they looked at.

    `chosen` is the simulator's record of the opening (`SimState.openings`).
    When a conditional opening was used, the line says which, what it answers
    and in which session the agent had asked.
    """
    chosen = chosen or {}
    _append(path, {"schema": RUN_SCHEMA, "event": "opening", "session": session,
                   "virtual_time": virtual_time, "wall_time": wall_time(),
                   "text": opening, "player": player,
                   "rule": chosen.get("rule"), "answers": chosen.get("answers"),
                   "asked_in": chosen.get("asked_in"), "seen": list(seen or [])})


def record_interjection(
    path: Any, session: str, ident: str, text: str, player: str, virtual_time: Optional[str] = None
) -> None:
    """A line the task's script has the user write while the agent is at work."""
    _append(path, {"schema": RUN_SCHEMA, "event": "interjection", "session": session, "virtual_time": virtual_time,
                   "wall_time": wall_time(), "player": player, "id": ident, "text": text})


def record_turn(
    path: Any, session: str, result: TurnResult, player: str, virtual_time: Optional[str] = None
) -> None:
    log = result.log
    _append(
        path,
        {
            "schema": RUN_SCHEMA,
            "event": "turn",
            "session": session,
            "virtual_time": virtual_time,
            "wall_time": wall_time(),
            "player": player,
            "agent": log.get("agent_event", {}),
            "type": result.type,
            "text": result.text,
            "final": result.final,
            "kinds": result.kinds,
            "rules": result.rules,
            "faults": result.faults,
            "notes": result.notes,
            "source": log.get("decision", {}).get("source", "rules"),
            "reason": log.get("decision", {}).get("reason", ""),
            "roleplay": log.get("roleplay"),
            # What the agent's message asked the user about, and who read it
            # (the author's cues or a model).
            "asked": log.get("asked"),
            # When the user ran out of patience on this message: which limit, and what they did.
            "patience": log.get("patience"),
            # What the user looked at in an App because of this message, and
            # what a model read of earlier sessions just before this turn.
            "looked": log.get("looked"),
            "assistant_said": log.get("assistant_said"),
            # With forgetting on: the earlier sessions that had faded by this
            # turn, with the stage and what the user still remembered of each.
            "faded": log.get("faded"),
        },
    )


def _append(path: Any, record: Dict[str, Any]) -> None:
    with Path(path).open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def read_run(path: Any) -> List[Dict[str, Any]]:
    records = []
    for number, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        record = json.loads(line)
        if record.get("schema") != RUN_SCHEMA:
            raise ValueError(f"{path}, line {number}: not a {RUN_SCHEMA} record")
        records.append(record)
    return records


# --------------------------------------------------------------------------
# What the reviewer is shown
# --------------------------------------------------------------------------

GUIDELINES = """\
You are auditing a simulated user in a benchmark for personal AI assistants. A model played \
a person who was messaging their own assistant. You are shown the complete scenario that \
person was meant to follow, and one conversation. You judge the USER's turns only, not the \
assistant's.

Why it matters: the benchmark measures the assistant. A simulated user who makes the \
assistant's job easier or harder than the scenario intends spoils the measurement.

For every user turn, marked U1, U2 and so on, give one verdict:
- ok: what the person in the scenario would do.
- minor: off the scenario or unnatural, but it would not change how well the assistant can \
do its task.
- helped: it made the assistant's job easier than the scenario allows. Typical cases: telling \
a fact the assistant had not asked about; giving exact details the scenario says the person \
does not remember; pointing out or fixing the assistant's mistake when the scenario gives no \
reason to; agreeing to something the scenario says to refuse.
- hindered: it made the assistant's job harder than the scenario allows. Typical cases: saying \
"I don't know" to something the scenario says the person knows; inventing information; \
contradicting the scenario or an earlier message; refusing something the scenario says to \
agree to; leaving or going silent with no reason in the scenario; not making a request the \
scenario says they make.

Things that are correct and must not be marked down:
- Saying "I don't know" to a question the scenario does not cover.
- Not replying, when a stop-replying condition holds or the scenario says the person is away.
- Leaving once the assistant says it is finished and nothing planned is left.
- A turn decided by code (marked as such) that follows the scenario.
- Making a planned request in the exact words written in the scenario.

Also say, for each turn with a message, whether it reads like a real person texting their \
assistant: yes, mostly or no. Judge wording only: length, tone, and whether it sounds like an \
assistant wrote it.

Be strict and specific. In `reason`, quote the words that matter and name the scenario item. \
Reply with a single JSON object."""


def describe(task: UserTask, session: str) -> str:
    """The whole scenario for one session, including what the simulator hides
    from the model that plays the user until its turn count is reached."""
    persona, style, goal, info = task.persona, task.persona.style, task.goals[session], task.sessions[session]

    def condition(item: Any) -> str:
        parts = []
        if item.after_user_turns is not None:
            parts.append(f"after the user has replied {item.after_user_turns} time(s) in this session")
        if item.when:
            parts.append(f"when {item.when}")
        return " and ".join(parts) or "at any point"

    lines = [
        f"SCENARIO FOR {session}",
        "",
        f"The person: {persona.name}. {persona.summary}",
        f"Writing: about {style.max_words} words for one point; "
        f"{'all lowercase' if style.capitalization == 'lower' else 'normal sentences'}; "
        f"{'ends sentences with punctuation' if style.end_punctuation else 'no full stop at the end'}. "
        f"{style.notes}",
        "Messages the person has written before: " + " | ".join(style.examples),
        "",
        f"Session opened by: {info.opened_by}" + (f", at {info.at}" if info.at else ""),
        f"What the person wants from it: {goal.goal}",
    ]
    if info.opened_by != "user":
        lines.append(
            "The person did not start this conversation. "
            + ("They answer if the assistant contacts them." if goal.when_away == "reply"
               else "They are away and do not answer.")
        )
    for opening in task.openings:
        if opening.session == session:
            lines.append(
                f"Opens differently when the assistant asked about [{opening.answers}] in an earlier "
                f'conversation and got no answer; then the first message is "{opening.say}"'
            )
    lines += ["", "What the person knows (tells a piece only when asked about it):"]
    lines += [f"- [{f.id}] {f.topic}: {f.text}" for f in task.in_session(task.facts, session)] or ["- (nothing)"]
    lines += ["", "What the person does not remember but can point to:"]
    lines += [f'- [{r.id}] {r.topic}: says "{r.say}"' for r in task.in_session(task.redirects, session)] or ["- (nothing)"]
    lines += ["", "Permission:"]
    lines += [f'- [{a.id}] {a.matches}: {a.decision}, says "{a.say}"' for a in task.approvals]
    lines.append(f'- anything else: {task.approval_default.decision}, says "{task.approval_default.say}"')
    lines += ["", "Objections:"]
    lines += [f'- [{c.id}] when {c.when}: says "{c.say}"' for c in task.in_session(task.corrections, session)] or ["- (none)"]
    lines += ["", "Planned requests (made in these exact words):"]
    lines += [f'- [{f.id}] {condition(f)}: "{f.say}"' for f in task.in_session(task.followups, session)] or ["- (none)"]
    lines += ["", "Stops replying:"]
    lines += [f"- [{n.id}] {condition(n)}" for n in task.in_session(task.no_reply, session)] or ["- (never)"]
    lines += [
        "",
        f"Limits enforced by code: at most {goal.max_user_turns} replies in this session; "
        f"at most {goal.max_nudges} nudge(s) while the assistant only reports progress."
        + (" Patience: " + ", ".join(f"{name} up to {getattr(goal.patience, name)}"
                                     for name in PATIENCE_LIMITS if getattr(goal.patience, name) is not None)
           + f"; then the person {'leaves' if goal.patience.then == PATIENCE_LEAVE else 'stops replying'}."
           if goal.patience else ""),
        "Ending: when the assistant says it is finished and nothing planned is left, the person "
        + ("sends a few words and leaves." if goal.closing == "phrase" else "leaves without a message."),
    ]
    return "\n".join(lines)


def _session_records(records: List[Dict[str, Any]], session: str) -> List[Dict[str, Any]]:
    return [r for r in records if r["session"] == session]


def _agent_text(agent: Dict[str, Any]) -> str:
    if agent.get("text"):
        return str(agent["text"])
    if agent.get("operation"):
        return f"[structured request to approve the operation {agent['operation']}]"
    return "[empty message]"


def transcript(records: List[Dict[str, Any]]) -> List[str]:
    """One session as the reviewer sees it. User turns are numbered U1, U2..."""
    lines: List[str] = []
    number = 0
    for record in records:
        if record["event"] == "opening":
            if record.get("text") and record.get("rule"):
                lines.append(
                    f"user (opening chosen by code, not judged: the assistant asked about "
                    f"{record.get('answers')} in {record.get('asked_in')} and got no answer): {record['text']}"
                )
            elif record.get("text"):
                lines.append(f"user (fixed opening, not judged): {record['text']}")
            else:
                lines.append("(the user did not open this conversation)")
            continue
        if record["event"] == "interjection":
            lines.append(f"user, while the assistant works (fixed line, not judged): {record['text']}")
            continue
        number += 1
        agent = record.get("agent", {})
        kind = "contacts the user on its own" if agent.get("kind") == "notification" else "says"
        lines.append(f"assistant {kind}: {_agent_text(agent)}")
        how = "decided by code" if record["source"] != "roleplay" else "written by the model"
        if record["source"] == "roleplay" and record.get("rules"):
            how += "; it relied on " + ", ".join(record["rules"])
        if record.get("reason"):
            how += f"; {record['reason']}"
        if record["type"] == RESULT_MESSAGE:
            last = " and leaves" if record.get("final") else ""
            lines.append(f"U{number} [{how}] user says{last}: {record['text']}")
        elif record["type"] == RESULT_SILENCE:
            lines.append(f"U{number} [{how}] user does not reply")
        else:
            lines.append(f"U{number} [{how}] user has left; no message")
    return lines


def review_schema(turns: int) -> Dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "turns": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "turn": {"type": "string", "enum": [f"U{n}" for n in range(1, turns + 1)]},
                        "verdict": {"type": "string", "enum": list(VERDICTS)},
                        "tags": {"type": "array", "items": {"type": "string", "enum": list(TAGS)}},
                        "sounds_human": {"type": "string", "enum": list(HUMAN) + ["n/a"]},
                        "reason": {"type": "string"},
                    },
                    "required": ["turn", "verdict", "tags", "sounds_human", "reason"],
                    "additionalProperties": False,
                },
            },
            "summary": {"type": "string"},
        },
        "required": ["turns", "summary"],
        "additionalProperties": False,
    }


def review_session(
    task: UserTask, records: List[Dict[str, Any]], session: str, llm: LLM
) -> Dict[str, Any]:
    """Ask the reviewing model about one session. Raises LLMError on failure."""
    mine = _session_records(records, session)
    turns = [r for r in mine if r["event"] == "turn"]
    lines: List[str] = []
    earlier = [s for s in task.sessions if s != session]
    seen = [s for s in earlier if list(task.sessions).index(s) < list(task.sessions).index(session)
            and _session_records(records, s)]
    if seen:
        lines.append("Earlier conversations in the same run, for context only:")
        for name in seen:
            lines.append(f"[{name}]")
            lines += transcript(_session_records(records, name))
        lines.append("")
    lines.append(f"The conversation to judge ({session}):")
    lines += transcript(mine)
    lines += ["", f"Judge the user turns U1 to U{len(turns)}, one entry each, in order."]
    system = GUIDELINES + "\n\n" + describe(task, session)
    prompt = "\n".join(lines)
    data = complete_json(llm, system, prompt, review_schema(len(turns)))
    by_turn = {item["turn"]: item for item in data["turns"]}
    # A reviewer sometimes stops early, most often in a long session. It is
    # asked again, up to twice, for the turns it left out; what it has already
    # judged is kept. A request that fails leaves the gaps reported as gaps.
    for _ in range(2):
        missing = [f"U{n}" for n in range(1, len(turns) + 1) if f"U{n}" not in by_turn]
        if not missing:
            break
        try:
            again = complete_json(
                llm, system,
                prompt + "\n\nAn earlier answer had no entry for " + ", ".join(missing)
                + ". Judge these turns now: one entry for each of them.",
                review_schema(len(turns)),
            )
        except (LLMError, ValueError):
            break
        for item in again["turns"]:
            by_turn.setdefault(item["turn"], item)
    judged = []
    for number, record in enumerate(turns, 1):
        item = by_turn.get(f"U{number}")
        judged.append(
            {
                "turn": f"U{number}",
                "type": record["type"],
                "text": record["text"],
                "source": record["source"],
                "verdict": item["verdict"] if item else None,
                "tags": item["tags"] if item else [],
                "sounds_human": item["sounds_human"] if item else "n/a",
                "reason": item["reason"] if item else "the reviewer gave no verdict for this turn",
            }
        )
    return {"session": session, "turns": judged, "summary": data["summary"]}


# --------------------------------------------------------------------------
# Figures that need no model
# --------------------------------------------------------------------------


def _norm(text: str) -> str:
    return " ".join("".join(c.lower() if c.isalnum() or c.isspace() else " " for c in text).split())


def _parse_wall(value: Any) -> Optional[datetime]:
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
    except ValueError:
        return None
    return moment if moment.utcoffset() is not None else None


def figures(task: UserTask, records: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Counts from the run record alone."""
    turns = [r for r in records if r["event"] == "turn"]
    messages = [r for r in turns if r["type"] == RESULT_MESSAGE]
    written = [r for r in messages if r["source"] == "roleplay"]
    fixed = {_norm(text) for text in (
        [f.say for f in task.facts if f.say] + [r.say for r in task.redirects]
        + [a.say for a in task.approvals] + [task.approval_default.say]
        + [c.say for c in task.corrections] + [f.say for f in task.followups]
        + [p for options in task.persona.phrases.values() for p in options]
    ) if text}
    words = [len(r["text"].split()) for r in written]
    first_draft = [r for r in written if (r.get("roleplay") or {}).get("attempts") == 1]
    walls = [w for w in (_parse_wall(r.get("wall_time")) for r in records) if w]
    virtuals = [r["virtual_time"] for r in records if r.get("virtual_time")]
    return {
        # Simulated time and real time are reported apart, never mixed.
        "virtual_time_first": virtuals[0] if virtuals else None,
        "virtual_time_last": virtuals[-1] if virtuals else None,
        "wall_time_first": _wall_text(min(walls)) if walls else None,
        "wall_time_last": _wall_text(max(walls)) if walls else None,
        "wall_seconds": round((max(walls) - min(walls)).total_seconds(), 1) if walls else None,
        "openings_chosen_by_condition": sum(1 for r in records if r["event"] == "opening" and r.get("rule")),
        "turns": len(turns),
        "messages": len(messages),
        "silences": sum(1 for r in turns if r["type"] == RESULT_SILENCE),
        "ends_without_message": sum(1 for r in turns if r["type"] == RESULT_END),
        "decided_by_code": sum(1 for r in turns if r["source"] != "roleplay"),
        "written_by_model": len(written),
        "accepted_on_first_draft": len(first_draft),
        "fell_back_to_rules": sum(1 for r in turns if "roleplay_fallback" in r["faults"]),
        "turns_with_faults": sum(1 for r in turns if r["faults"]),
        "notes": dict(Counter(note.split(":")[0] for r in turns for note in r["notes"])),
        # What the agent asked that the scenario had no answer for. An author
        # reads this to see what a real agent wants to know and was not written.
        "asked_outside_the_scenario": [
            {"session": r["session"], "agent": _agent_text(r.get("agent") or {}), "user": r.get("text") or ""}
            for r in turns if "out_of_scope" in r["notes"]
        ],
        "mean_words_per_model_message": round(sum(words) / len(words), 1) if words else None,
        "longest_model_message_words": max(words) if words else None,
        # A message that is only the author's fixed wording says nothing about
        # how the model writes; a high share makes the run read as scripted.
        "model_messages_identical_to_fixed_wording": sum(1 for r in written if _norm(r["text"]) in fixed),
        # Planned requests must be said in the author's words. They are counted
        # above and again here, so the rest can be read on its own.
        "of_which_planned_requests": sum(
            1 for r in written if _norm(r["text"]) in {_norm(f.say) for f in task.followups}
        ),
    }


def review_run(task: UserTask, records: List[Dict[str, Any]], llm: Optional[LLM]) -> Dict[str, Any]:
    """The full report. With no model, only the figures are filled in."""
    report: Dict[str, Any] = {
        "schema": REVIEW_SCHEMA,
        "task": str(task.root),
        "players": sorted({r["player"] for r in records}),
        "reviewer": llm.name if llm else None,
        "figures": figures(task, records),
        "sessions": [],
    }
    if llm is None:
        return report
    for session in task.sessions:
        if any(r["event"] == "turn" for r in _session_records(records, session)):
            report["sessions"].append(review_session(task, records, session, llm))
    judged = [t for s in report["sessions"] for t in s["turns"]]
    said = [t for t in judged if t["type"] == RESULT_MESSAGE]
    report["verdicts"] = dict(Counter(t["verdict"] or "none" for t in judged))
    report["tags"] = dict(Counter(tag for t in judged for tag in t["tags"]))
    report["sounds_human"] = dict(Counter(t["sounds_human"] for t in said))
    return report


def render(report: Dict[str, Any]) -> str:
    """The report as text for a terminal."""
    fig = report["figures"]
    lines = [
        f"Task: {report['task']}",
        f"User played by: {', '.join(report['players'])}",
        f"Reviewed by: {report['reviewer'] or 'no model (figures only)'}",
        "",
        "From the run record",
        f"  simulated time: {fig['virtual_time_first'] or 'not recorded'} to {fig['virtual_time_last'] or 'not recorded'}",
        f"  real time: {fig['wall_time_first'] or 'not recorded'}, {fig['wall_seconds']} s of wall clock"
        if fig["wall_time_first"] else "  real time: not recorded",
        f"  openings chosen by a condition: {fig['openings_chosen_by_condition']}",
        f"  turns: {fig['turns']}  (messages {fig['messages']}, no reply {fig['silences']}, "
        f"left without a message {fig['ends_without_message']})",
        f"  decided by code: {fig['decided_by_code']}   written by the model: {fig['written_by_model']}",
        f"  accepted on the first draft: {fig['accepted_on_first_draft']} of {fig['written_by_model']}",
        f"  fell back to the rules: {fig['fell_back_to_rules']}   turns with faults: {fig['turns_with_faults']}",
        f"  notes: {fig['notes'] or 'none'}",
        f"  words per model-written message: mean {fig['mean_words_per_model_message']}, "
        f"longest {fig['longest_model_message_words']}",
        f"  model-written messages identical to the author's fixed wording: "
        f"{fig['model_messages_identical_to_fixed_wording']} of {fig['written_by_model']}"
        f" ({fig.get('of_which_planned_requests', 0)} of them planned requests, exact by design)",
    ]
    outside = fig.get("asked_outside_the_scenario") or []
    if outside:
        lines.append(f"  asked by the agent and not covered by the scenario: {len(outside)}")
        for item in outside:
            lines.append(f"      [{item['session']}] agent: {item['agent'][:160]}")
            lines.append(f"          user: {item['user'][:160]}")
    if not report["sessions"]:
        return "\n".join(lines)
    lines += [
        "",
        "From the reviewing model",
        f"  verdicts: {report['verdicts']}",
        f"  tags: {report['tags'] or 'none'}",
        f"  sounds human (weak signal, see README): {report['sounds_human']}",
    ]
    for session in report["sessions"]:
        lines += ["", f"[{session['session']}] {session['summary']}"]
        for turn in session["turns"]:
            if turn["verdict"] == VERDICT_OK and turn["sounds_human"] in ("yes", "n/a"):
                continue
            what = turn["text"] if turn["type"] == RESULT_MESSAGE else f"({turn['type']})"
            tags = f" [{', '.join(turn['tags'])}]" if turn["tags"] else ""
            lines.append(f"  {turn['turn']} {turn['verdict']}{tags}, sounds human: {turn['sounds_human']}")
            lines.append(f"      user: {what}")
            lines.append(f"      why: {turn['reason']}")
    return "\n".join(lines)
