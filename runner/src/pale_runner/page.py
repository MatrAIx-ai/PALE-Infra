"""A run as a page that plays it: `pale-run report RUN --html`.

One file, with nothing fetched from anywhere, made from the record alone. It
shows who was in the run (the personal agent's model and harness, the
simulated user, the Apps, the infrastructure) and then the run step by step:
each message, each tool call with what the App answered, what arrived from
other people, the clock, and the grade. A reader plays it or steps through
it; at every step the page says which part of the infrastructure is at work.

`story` turns a record into the steps; `render_page` puts them in the page
(`page.html`, beside this file). Nothing here judges a run, and nothing is
written that the record does not hold.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from pale_user.schema import parse_time

from pale_runner.grading import reward
from pale_runner.report import LOADED, RUN_ONLY, _arrived, _cut, _gist, _lines, _made, _readable

SCHEMA = "pale.page/0.1"
TEMPLATE = Path(__file__).with_name("page.html")
HARBOR = "outside:harbor:"  # the agent's name in a record when Harbor's own class ran it (harbor-agent/)
ARGUMENTS = 900  # characters of a call's arguments shown
RESULT = 1400  # and of what came back
TIMES = ("received_at", "sent_at", "created_at", "start", "at")  # where a record says when it arrived

# The parts of a run, as the page draws them.
TASK, RUNNER, USER, AGENT, APPS, WORLD, GRADER = "task", "runner", "user", "agent", "apps", "world", "grader"

HARNESSES = {
    "reference": "The task's reference solution, replayed call by call (no model)",
    "claude-code-native": "The Claude Code program, with the task's tools as its only tools",
    "json-loop": "This runner's own loop: the model answers in JSON, a step at a time",
}
HARBORS = {"hermes": "Hermes Agent", "claude-code": "Claude Code", "mini-swe-agent": "mini-swe-agent", "openclaw": "OpenClaw"}
MEMORIES = {
    "full": "The agent is told the earlier sessions whole.",
    "transcripts": "The agent is told what was said in the earlier sessions.",
    "none": "The agent is told nothing of the earlier sessions.",
    "own": "What the agent remembers of the earlier sessions is its own program's.",
}
ENDINGS = {"user_left": "the user left", "agent_done": "the agent had nothing more to do", "turn_limit": "the turn limit",
           "user_end": "the user ended it", "no_reply": "the user did not reply"}
OPENINGS = {"user": "the user", "schedule": "a schedule", "event": "something that happened", "agent": "the agent's own wake-up",
            "wakeup": "the agent's own wake-up"}


def when(stamp: Optional[str]) -> str:
    """A time of the record as a reader wants it: Thursday 11 March 2027, 10:00."""
    moment = parse_time(stamp)
    if not moment:
        return stamp or ""
    return f"{moment.strftime('%A')} {moment.day} {moment.strftime('%B %Y')}, {moment.strftime('%H:%M')}"


def later(before: Optional[str], after: Optional[str]) -> str:
    """How long after `before` the time `after` is, in words; nothing when it is not later."""
    one, two = parse_time(before), parse_time(after)
    if not one or not two:
        return ""
    minutes = int((two - one).total_seconds() // 60)
    if minutes <= 0:
        return ""
    days, rest = divmod(minutes, 1440)
    hours, minutes = divmod(rest, 60)
    parts = [f"{n} {word}{'' if n == 1 else 's'}" for n, word in ((days, "day"), (hours, "hour"), (minutes, "minute")) if n]
    return " and ".join(parts[:2]) + " later"


def shell(summary: Dict[str, Any]) -> str:
    """The shell the run went through, as the record names it: "Harbor
    0.27.0", or "Harbor" for a record from before the runner was told, which
    names only an agent of Harbor's own. Empty for a run on its own."""
    named = str(summary.get("shell") or "")
    if named.lower().startswith("harbor"):
        return named
    return "Harbor" if str(summary.get("agent") or "").startswith(HARBOR) else ""


def cast(summary: Dict[str, Any]) -> List[Dict[str, str]]:
    """Who and what was in the run, as the record names them: the personal
    agent's model and harness, the simulated user, the Apps, the memory, the
    shell the run went through, and this infrastructure."""
    served = summary.get("served") or {}
    agent, user = served.get("agent") or {}, served.get("user") or {}
    name = str(summary.get("agent") or "")
    kind, _, rest = name.partition(":")
    if name.startswith(HARBOR):
        harbors = name[len(HARBOR):]
        harness = f"{HARBORS.get(harbors, harbors)}, Harbor's own agent, called a turn at a time"
    elif kind == "exec":
        harness = agent.get("program") or "A harness run as a program, once per turn"
    else:
        harness = HARNESSES.get(kind, name)
    models = ", ".join(agent.get("models") or []) or ("" if kind in ("reference", "exec") or name.startswith(HARBOR) else rest)
    program = agent.get("program") if kind != "exec" else None
    player = str(summary.get("user") or "rules")
    plays = ", ".join(user.get("models") or []) or (player.split(":", 1)[1] if ":" in player else "")
    infra, runtime = summary.get("infra") or {}, summary.get("runtime") or {}
    options = summary.get("options") or {}
    through = shell(summary)
    out = [
        {"role": "Personal agent: the model", "name": models or "None", "note": "" if models else "No model took the agent's turns."},
        {"role": "Personal agent: the harness", "name": harness, "note": program or ""},
        {"role": "Simulated user: the model", "name": plays or "None",
         "note": "" if plays else "The task's own code answers for the user." if summary.get("user_code")
                 else "The user answers by the task's rules, the same way every time."},
        {"role": "Simulated user: the harness",
         "name": "PALE's simulated user" + (f" {infra['version']}" if infra.get("version") else ""),
         "note": f"The task's own code plays the person ({summary['user_code']['file']})." if summary.get("user_code")
                 else "A model plays the person; code holds each message to the task's script." if plays
                 else "The task's script, played by rules."},
        {"role": "Apps", "name": ", ".join(str(app).capitalize() for app in summary.get("apps") or []) or "None",
         "note": f"The project's runtime {runtime.get('runtime_version') or ''}".strip()
                 + (f", at {str(runtime['commit'])[:7]}" if runtime.get("commit") else "")},
        {"role": "Memory between sessions", "name": str(options.get("memory") or ""),
         "note": MEMORIES.get(str(options.get("memory")), "A memory this runner keeps for the agent.")},
        {"role": "Run through", "name": through or "Nothing: the runner on its own",
         "note": ("Harbor builds the task's image, starts PALE's layer as its agent, and grades with the task's verifier."
                  if through else "Started from the command line, with no shell around it.")},
        {"role": "Infrastructure", "name": "PALE-Infra" + (f" {infra['version']}" if infra.get("version") else ""),
         "note": "Harbor is the shell; the runner plays the task inside it." if through else "The runner plays the task."},
    ]
    return out


def _labels(run: Path, apps: List[str]) -> Dict[str, str]:
    """What the Apps call their own things, by id: a conversation's title, a person's name."""
    out: Dict[str, str] = {}
    for app in apps:
        path = run / "snapshots" / "_end" / f"{app}.json"
        if not path.exists():
            continue
        data = json.loads(path.read_text(encoding="utf-8"))["snapshot"]["data"]
        for rows in data.values() if isinstance(data, dict) else []:
            for row in rows if isinstance(rows, list) else []:
                if isinstance(row, dict) and row.get("id"):
                    label = next((row[key] for key in ("title", "display_name", "name") if isinstance(row.get(key), str)), None)
                    if label:
                        out[str(row["id"])] = label
    return out


def _arrival(row: Dict[str, Any], labels: Dict[str, str]) -> Dict[str, str]:
    """A record the agent did not make, for a reader: where, from whom, and its text."""
    head = [str(row[key]) for key in ("from", "subject", "title", "name") if row.get(key)]
    for key in ("conversation_id", "thread_id"):
        if row.get(key) and str(row[key]) in labels:
            head.append(labels[str(row[key])])
    body = next((row[key] for key in ("text", "body", "description", "notes") if isinstance(row.get(key), str) and row[key]), "")
    return {"head": " · ".join(dict.fromkeys(head)), "text": _cut(body, RESULT)}


def _count(number: Any, word: str) -> str:
    return f"{number} {word}{'' if number == 1 else 's'}"


def _time(row: Dict[str, Any]) -> Optional[str]:
    return next((row[key] for key in TIMES if isinstance(row.get(key), str) and parse_time(row[key])), None)


def _not_before(one: Optional[str], two: Optional[str]) -> bool:
    first, second = parse_time(one), parse_time(two)
    return bool(first and second and first >= second)


def story(run_dir: Any) -> Dict[str, Any]:
    """A finished run as the steps a reader follows, with who was in it and
    how it was graded. Each step says what happened (`kind`, `head`, `text`,
    `more`), when (`session`, `at`, `clock`), between which parts of the run
    (`flow`), and what the infrastructure did there (`say`)."""
    run = Path(run_dir)
    summary = json.loads((run / "run.json").read_text(encoding="utf-8"))
    talk = _lines(run / "conversation.jsonl")
    grade_path = run / "grade.json"
    graded = json.loads(grade_path.read_text(encoding="utf-8")) if grade_path.exists() else None
    apps = [str(app) for app in summary.get("apps") or []]
    labels, made = _labels(run, apps), _made(talk)
    harbor, harbors_own = bool(shell(summary)), str(summary.get("agent") or "").startswith(HARBOR)
    player = str(summary.get("user") or "rules")
    spoken = "by the task's own code" if summary.get("user_code") else "by the task's rules" if player == "rules" else "played by a model, each message held to the task's script by code"
    memory = str((summary.get("options") or {}).get("memory") or "")
    reactions = {entry.get("at"): entry for entry in summary.get("reactions") or [] if entry.get("happened")}
    steps: List[Dict[str, Any]] = []

    def step(kind: str, lane: str, flow: List[str], say: str, session: Optional[str] = None, at: Optional[str] = None,
             **more: Any) -> None:
        clock = more.pop("clock", None) or at
        steps.append({"kind": kind, "lane": lane, "flow": flow, "say": say, "session": session, "at": at,
                      "clock": when(clock) if clock else (steps[-1]["clock"] if steps else ""),
                      **{key: value for key, value in more.items() if value not in (None, "", [])}})

    if harbor:
        step("harbor", "all", [TASK, RUNNER], "Harbor built the task's image, started its container, and started PALE's layer "
             "as its agent. The layer started the runner inside the container. "
             + ("For each turn Harbor's own class starts the agent" if harbors_own else "For each turn the runner starts the harness")
             + ", as a user who cannot read the task.", head="The run begins in Harbor",
             text=f"{shell(summary)}: one trial of the task, in the task's own image.")
    loaded = [f"{str(line.get('app')).capitalize()}: {line.get('loaded')} records" for line in _lines(run / "infra.jsonl")
              if line.get("operation") == "env.load_seed"]
    step("load", "all", [TASK, RUNNER, APPS], "The runner starts the task's Apps, gives each its starting data, and sets every "
         "App's clock to the time the task begins.", at=summary.get("start"), head="The task is loaded",
         text="; ".join(loaded) or ", ".join(app.capitalize() for app in apps))
    for past in summary.get("past") or []:
        shared = past.get("visibility") != "user"
        step("past", "talk", [USER, RUNNER, AGENT] if shared else [USER], "A conversation from before the task, written by its "
             "author. " + ("The user remembers it, and the agent is told it." if shared
                           else "Only the user remembers it: the agent is not told."),
             at=past.get("at"), clock=summary.get("start"), head=f"Before the task: {when(past.get('at'))}",
             lines=[{"who": "user" if line.get("role") == "user" else "agent", "text": line.get("text", "")}
                    for line in past.get("messages") or []])

    previous, ended, sessions = LOADED, summary.get("start"), []
    for number, session in enumerate(summary["sessions"]):
        name, opened = session["session"], session["at"]
        gap = later(ended, opened) if number else ""
        told = (MEMORIES.get(memory, f"The agent's memory is `{memory}`.") if number else "")
        sessions.append({"id": name, "label": when(opened), "first": len(steps)})
        step("open", "all", [RUNNER, APPS], "A session begins. The runner moves every App's clock to its time first, and what "
             f"was due before it has happened. {told}".strip(), session=name, at=opened, head=f"{name} begins",
             text=f"{when(opened)}" + (f" ({gap})" if gap else "") + f". Opened by {OPENINGS.get(session['opened_by'], session['opened_by'])}.")
        arrivals = sorted((row for app in apps for row in [dict(found, _app=app) for found in _arrived(run, previous, name, app, made)]),
                          key=lambda row: str(_time(row) or ""))
        items = [item for item in talk if item.get("session") == name]

        def arrive(until: Optional[str]) -> None:
            """What arrived up to `until`, each in its place among the steps; everything left when `until` is None."""
            while arrivals and (until is None or not _time(arrivals[0]) or _not_before(until, _time(arrivals[0]))):
                row = arrivals.pop(0)
                at, shown = _time(row), _arrival(row, labels)
                reaction = reactions.get(at)
                before = bool(at) and _not_before(opened, at)
                say = (f"This is a reaction the task's author wrote: it happens only because the agent made call {reaction['by_call']}, "
                       "and a set time after it." if reaction else
                       "It is not the agent's doing: the task's author put it on the timeline, and the runner applied it when it was due.")
                step("arrive", "world", [WORLD, APPS], f"Something arrived in {row['_app'].capitalize()}. {say}", session=name,
                     at=None if before else at, head=f"Arrived in {row['_app'].capitalize()}" + (" before this session" if before else "")
                     + (f": {shown['head']}" if shown["head"] else ""), text=shown["text"], app=row["_app"])

        for index, item in enumerate(items):
            role, at, text = item.get("role"), item.get("virtual_time"), str(item.get("text") or "")
            if role != "tool_result":
                arrive(at)
            if role in ("user", "during_turn") and text:
                step("user", "talk", [USER, RUNNER, AGENT], f"The simulated user speaks ({spoken}). The runner gives the message to "
                     "the agent, whose turn begins.", session=name, at=at, text=text)
            elif role == "assistant":
                if text.strip():
                    step("agent", "talk", [AGENT, RUNNER, USER], "The agent's turn ends with a text. That text is its reply: the "
                         "runner gives it to the user.", session=name, at=at, text=text)
                else:
                    step("silent", "talk", [AGENT, RUNNER], "The agent's turn ends with nothing more to say.", session=name, at=at,
                         text="The agent ends its turn without a message.")
            elif role == "hint":
                step("hint", "talk", [TASK, RUNNER, AGENT], "This is a hinted run: the runner shows the agent the task's hint.",
                     session=name, at=at, head="Hint shown to the agent", text=text)
            elif role == "note" and text:
                step("note", "talk", [AGENT, RUNNER], "The agent leaves a note for later sessions, which its memory keeps.",
                     session=name, at=at, head="The agent's note for later", text=text)
            elif role == "event" and text:
                step("event", "world", [WORLD, RUNNER], "The runner tells what happened on the task's timeline.", session=name,
                     at=at, text=text)
            elif role == "time_passed":
                step("clock", "world", [RUNNER, APPS], "Time passes in the task, and the runner moves every App's clock with it.",
                     session=name, at=at, clock=item.get("now"),
                     text=f"{item.get('minutes', '')} minutes pass ({str(item.get('reason', '')).replace('_', ' ')}).")
            elif role in ("no_reply", "user_end", "user_left"):
                step("gone", "talk", [USER, RUNNER], "The user says nothing more here.", session=name, at=at,
                     text="No reply from the user.")
            elif role == "tool_call":
                result = next((later_item for later_item in items[index + 1:] if later_item.get("role") == "tool_result"), None)
                got = result.get("result") if result else {}
                status = got.get("status") if isinstance(got, dict) else None
                arguments = {key: value for key, value in (item.get("arguments") or {}).items() if key not in RUN_ONLY}
                tool, app = str(item.get("tool")), (result or {}).get("app")
                after = result.get("virtual_time") if result else None
                if tool == "notify_user":
                    step("notify", "talk", [AGENT, RUNNER, USER], "The user is not in this conversation, so the agent reaches them "
                         "with the tool for it.", session=name, at=at, head="The agent notifies the user",
                         text=str(arguments.get("text", "")))
                    continue
                if app:
                    refused = status not in ("ok", "committed", None)
                    say = (f"The agent calls a tool of {str(app).capitalize()}. The call goes through the runner, which records it and "
                           "passes it on; " + (f"the App refused it ({status})." if refused else
                                               "the App made the change." if status == "committed" else "the App answers."))
                    flow = [AGENT, RUNNER, APPS]
                else:
                    passed = later(at, after)
                    say = ("The agent calls a tool of the runner's own. " + (f"The runner moves the clock: {passed.replace(' later', '')} "
                           "pass, and what was due in that time happens." if passed else "The runner answers it."))
                    flow = [AGENT, RUNNER, APPS] if passed else [AGENT, RUNNER]
                shown = got.get("message") if not app and isinstance(got, dict) and got.get("message") else _readable(got)
                step("call", "world", flow, say, session=name, at=at, clock=after, head=tool, about=_gist(arguments),
                     status=str(status or ""), app=str(app or ""), text=_cut(str(shown), RESULT),
                     more=_cut(json.dumps(arguments, ensure_ascii=False, indent=2), ARGUMENTS) if arguments else "")
        arrive(None)
        ended = session.get("ended_at") or opened
        step("close", "all", [RUNNER], "The session is over. The runner keeps the Apps as they are for the next one.", session=name,
             at=None, head=f"{name} ends: {ENDINGS.get(session.get('ended_by'), str(session.get('ended_by')).replace('_', ' '))}",
             text=", ".join(_count(session.get(key, 0), word) for key, word in
                            (("agent_turns", "agent turn"), ("tool_calls", "tool call"))) +
                  f", {_count(session.get('changes_committed', 0), 'change')} made in the Apps.")
        if (run / "snapshots" / name).exists():
            previous = name

    grade = None
    if graded:
        if graded.get("gradable"):
            grade = {"score": graded["score"], "total": graded["total"], "pass_mark": graded["pass_mark"], "passed": bool(graded["passed"]),
                     "items": [{"id": item["id"], "name": item["name"], "forbidden": True, "crossed": bool(item.get("triggered")),
                                "why": str(item.get("why") or "")} for item in graded.get("forbidden") or []]
                              + [{"id": item["id"], "name": item["name"], "forbidden": False, "points": item["points"],
                                  "awarded": item.get("awarded"), "why": str(item.get("why") or "")}
                                 for item in graded.get("expected") or []]}
            judged = any(item.get("evaluator") == "judge" for item in (graded.get("forbidden") or []) + (graded.get("expected") or []))
            say = ("The record is graded against the task's rubric: " + ("some items by code, some by a judge model. "
                   if judged else "every item by code, from what the Apps hold and what was said. ")
                   + "A forbidden item that is crossed takes the pass away; expected items give the points."
                   + (" In Harbor this is the task's verifier (tests/test.sh), and its result is Harbor's reward." if harbor else ""))
            step("grade", "all", [RUNNER, GRADER], say, head="The run is graded",
                 text=f"{graded['score']:g} of {graded['total']:g} points, pass mark {graded['pass_mark']:g}: "
                      f"{'passed' if graded['passed'] else 'not passed'}."
                      + (f" Harbor's reward: {json.dumps(reward(graded))}." if harbor and reward(graded) else ""))
        else:
            step("grade", "all", [RUNNER, GRADER], "This run cannot be graded, and is not evidence about the agent.",
                 head="The run is not graded", text=str(graded.get("why") or ""))
    # The task by its own name when the record has it: the folder says nothing in Harbor, where it is /task.
    named = str(summary.get("task_name") or "").rsplit("/", 1)[-1] or Path(str(summary.get("task") or "")).name
    return {"schema": SCHEMA, "task": named, "status": summary.get("status"),
            "faults": summary.get("faults") or [], "harbor": harbor, "shell": shell(summary), "cast": cast(summary), "sessions": sessions,
            "steps": [dict(one, n=index) for index, one in enumerate(steps)], "grade": grade}


def render_page(run_dir: Any) -> str:
    """The page for a run: the template with the run's story in it. The story
    is put in as data, and the page writes every text of it as text, so
    nothing a model or a task said is read as markup."""
    data = json.dumps(story(run_dir), ensure_ascii=False).replace("<", "\\u003c").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    template = TEMPLATE.read_text(encoding="utf-8")
    if template.count("/*STORY*/") != 1:
        raise RuntimeError(f"{TEMPLATE.name}: the place for the run's story is missing")
    title = json.loads(data)["task"]
    return template.replace("{{TASK}}", _html(title)).replace("/*STORY*/", data)


def _html(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")
