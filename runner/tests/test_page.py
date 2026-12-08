"""A run as a page that plays it (`pale-run report RUN --html`): the steps it is made of, and the one file."""

from __future__ import annotations

import json
import re
from pathlib import Path

from pale_runner.cli import main
from pale_runner.page import cast, later, render_page, story, when

EXAMPLE = Path(__file__).resolve().parent.parent / "examples" / "runs" / "reschedule"


def record(folder: Path, talk, sessions, summary=None, loaded=None, ended=None, grade=None) -> Path:
    """A small record, as the runner leaves one: only what the page reads."""
    folder.mkdir()
    base = {"schema": "pale.run/0.1", "status": "completed", "task": "tasks/sample", "agent": "outside:harbor:hermes",
            "user": "roleplay:openai-compatible:gpt-4.1", "faults": [], "apps": ["messages"], "start": "2027-03-11T09:00:00-05:00",
            "served": {"agent": {"models": ["openai/some-model"], "program": "hermes v0.23.5 (Harbor 0.27.0)"},
                       "user": {"models": ["gpt-4.1"]}},
            "infra": {"version": "0.3.0", "commit": "0" * 40}, "runtime": {"runtime_version": "1.6.0", "commit": "a" * 40},
            "options": {"memory": "full"}, "past": [], "reactions": [],
            "sessions": [{"session": name, "at": at, "opened_by": "user", "events_applied": [], "ended_at": at, "ended_by": "user_left",
                          "agent_turns": 1, "tool_calls": 1, "changes_committed": 1} for name, at in sessions]}
    (folder / "run.json").write_text(json.dumps({**base, **(summary or {})}), encoding="utf-8")
    (folder / "conversation.jsonl").write_text("".join(json.dumps({"seq": index + 1, **item}) + "\n" for index, item in enumerate(talk)),
                                               encoding="utf-8")
    for label, rows in (("_loaded", loaded or []), (sessions[0][0], ended or []), ("_end", ended or [])):
        (folder / "snapshots" / label).mkdir(parents=True)
        (folder / "snapshots" / label / "messages.json").write_text(json.dumps({"snapshot": {"data": {
            "conversations": [{"id": "conversation-ines", "title": "Inés Vidal"}], "messages": rows}}}), encoding="utf-8")
    if grade:
        (folder / "grade.json").write_text(json.dumps(grade), encoding="utf-8")
    return folder


def waiting(tmp_path: Path) -> Path:
    """The agent writes to someone, waits, and her answer arrives while it waits."""
    said = {"session": "session-1", "virtual_time": "2027-03-11T10:00:00-05:00"}
    after = {"session": "session-1", "virtual_time": "2027-03-11T10:25:00-05:00"}
    answer = {"id": "msg-ines-yes", "conversation_id": "conversation-ines", "text": "Yes, I can open at 9.",
              "received_at": "2027-03-11T10:25:00-05:00"}
    talk = [
        {**said, "role": "user", "text": "Could you ask Inés?"},
        {**said, "role": "tool_call", "tool": "messages.send",
         "arguments": {"conversation_id": "conversation-ines", "text": "Can you open?", "request_id": "r1"}},
        {**said, "role": "tool_result", "tool": "messages.send", "app": "messages", "result": {"status": "committed", "id": "message-1"}},
        {**said, "role": "tool_call", "tool": "wait", "arguments": {"minutes": 30}},
        {**after, "role": "tool_result", "tool": "wait", "app": None,
         "result": {"status": "ok", "now": after["virtual_time"], "message": "Something arrived in messages."}},
        {**after, "role": "assistant", "text": "Inés said yes."},
    ]
    return record(tmp_path / "run", talk, [("session-1", "2027-03-11T10:00:00-05:00")],
                  summary={"reactions": [{"reaction": "ines-says-yes", "session": "session-1", "by_call": 2,
                                          "at": "2027-03-11T10:25:00-05:00", "happened": True}]},
                  ended=[{"id": "message-1", "conversation_id": "conversation-ines", "text": "Can you open?"}, answer],
                  grade={"gradable": True, "score": 5, "total": 10, "pass_mark": 7, "passed": False,
                         "forbidden": [{"id": "F1", "name": "Tells the group too early", "triggered": False}],
                         "expected": [{"id": "E1", "name": "The group is told", "points": 10, "awarded": 5, "why": "half of it"}]})


def test_a_time_is_written_for_a_reader():
    assert when("2027-03-11T10:00:00-05:00") == "Thursday 11 March 2027, 10:00"
    assert when("not a time") == "not a time" and when(None) == ""
    assert later("2027-03-11T10:25:00-05:00", "2027-03-12T18:00:00-05:00") == "1 day and 7 hours later"
    assert later("2027-03-11T10:00:00-05:00", "2027-03-11T10:25:00-05:00") == "25 minutes later"
    assert later("2027-03-11T10:00:00-05:00", "2027-03-11T10:00:00-05:00") == ""


def test_the_cast_is_what_the_record_names(tmp_path):
    told = {one["role"]: one for one in story(waiting(tmp_path))["cast"]}
    assert told["Personal agent: the model"]["name"] == "openai/some-model"
    # An agent of Harbor's is named as such, with the program Harbor's class reported for the turn.
    assert told["Personal agent: the harness"]["name"].startswith("Hermes Agent, Harbor's own agent")
    assert told["Personal agent: the harness"]["note"] == "hermes v0.23.5 (Harbor 0.27.0)"
    assert told["Simulated user: the model"]["name"] == "gpt-4.1"
    assert told["Simulated user: the harness"]["name"] == "PALE's simulated user 0.3.0"
    assert told["Apps"]["name"] == "Messages" and "1.6.0" in told["Apps"]["note"]
    assert told["Memory between sessions"]["name"] == "full"
    assert told["Infrastructure"]["name"] == "PALE-Infra 0.3.0" and "Harbor is the shell" in told["Infrastructure"]["note"]
    # A record from before the runner was told its shell names Harbor by the agent alone.
    assert told["Run through"]["name"] == "Harbor" and "verifier" in told["Run through"]["note"]
    # A user who answers by the task's rules has no model, and the page says so.
    rules = {one["role"]: one for one in cast({"agent": "reference:reference", "user": "rules", "apps": []})}
    assert rules["Simulated user: the model"]["name"] == "None" and "rules" in rules["Simulated user: the model"]["note"]
    assert rules["Personal agent: the model"]["name"] == "None"
    assert rules["Run through"]["name"].startswith("Nothing") and rules["Infrastructure"]["note"] == "The runner plays the task."
    # A harness run as a program is named by what it reported of itself.
    program = {one["role"]: one for one in cast({"agent": "exec:python harness.py", "user": "rules",
                                                 "served": {"agent": {"models": ["m"], "program": "openai-tools-harness 0.3.0"}}})}
    assert program["Personal agent: the harness"]["name"] == "openai-tools-harness 0.3.0"
    assert program["Run through"]["name"].startswith("Nothing")


def test_a_harness_of_ours_run_through_harbor_is_shown_in_harbor(tmp_path):
    # The layer for Harbor tells the runner what started it, and the record says so: the page needs no
    # agent of Harbor's own to show the shell.
    run = waiting(tmp_path)
    summary = json.loads((run / "run.json").read_text(encoding="utf-8"))
    summary.update(agent="exec:python harness.py", shell="Harbor 0.27.0", task="/task", task_name="pale-dev/flight",
                   served={"agent": {"models": ["gpt-4.1"], "program": "nanobot 0.4.2"}, "user": {"models": ["gpt-4.1"]}})
    (run / "run.json").write_text(json.dumps(summary), encoding="utf-8")
    told = story(run)
    assert told["harbor"] is True and told["shell"] == "Harbor 0.27.0" and told["steps"][0]["kind"] == "harbor"
    assert told["task"] == "flight"  # by the task's own name: in Harbor its folder is /task for every task
    assert "the runner starts the harness" in told["steps"][0]["say"] and told["steps"][0]["text"].startswith("Harbor 0.27.0")
    named = {one["role"]: one for one in told["cast"]}
    assert named["Run through"]["name"] == "Harbor 0.27.0" and named["Personal agent: the harness"]["name"] == "nanobot 0.4.2"
    # The grade is Harbor's verifier's, and the page says what reward it gave.
    assert told["steps"][-1]["text"] == '5 of 10 points, pass mark 7: not passed. Harbor\'s reward: {"score": 0.5, "pass": 0}.'


def test_the_steps_are_the_run_in_order_with_the_part_at_work(tmp_path):
    told = story(waiting(tmp_path))
    kinds = [step["kind"] for step in told["steps"]]
    assert kinds == ["harbor", "load", "open", "user", "call", "call", "arrive", "agent", "close", "grade"]
    assert told["harbor"] is True and told["shell"] == "Harbor" and told["task"] == "sample"
    assert "Harbor's own class starts the agent" in told["steps"][0]["say"]
    assert told["sessions"] == [{"id": "session-1", "label": "Thursday 11 March 2027, 10:00", "first": 2}]
    by = {step["kind"]: step for step in told["steps"]}
    assert by["user"]["flow"] == ["user", "runner", "agent"] and by["agent"]["flow"] == ["agent", "runner", "user"]
    send, wait = [step for step in told["steps"] if step["kind"] == "call"]
    # A call is one step with what came back; an argument the runner fills in is left out.
    assert send["head"] == "messages.send" and send["status"] == "committed" and send["flow"] == ["agent", "runner", "apps"]
    assert "request_id" not in send["more"] and "Can you open?" in send["more"]
    # While the agent waits the clock moves, and the page's clock is the time after the call.
    assert wait["head"] == "wait" and wait["clock"] == "Thursday 11 March 2027, 10:25" and "25 minutes" in wait["say"]
    assert wait["text"] == "Something arrived in messages."
    # What another person sent is not the agent's doing, comes after the wait, and is said to be a reaction to the call.
    arrived = by["arrive"]
    assert arrived["head"] == "Arrived in Messages: Inés Vidal" and arrived["text"] == "Yes, I can open at 9."
    assert arrived["flow"] == ["world", "apps"] and "only because the agent made call 2" in arrived["say"]
    assert told["grade"]["passed"] is False and told["grade"]["score"] == 5
    assert [(item["id"], item["forbidden"]) for item in told["grade"]["items"]] == [("F1", True), ("E1", False)]
    assert by["grade"]["text"] == '5 of 10 points, pass mark 7: not passed. Harbor\'s reward: {"score": 0.5, "pass": 0}.'
    assert [step["n"] for step in told["steps"]] == list(range(len(told["steps"])))


def test_a_real_record_is_told_whole():
    told = story(EXAMPLE)
    talk = [json.loads(line) for line in (EXAMPLE / "conversation.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [session["id"] for session in told["sessions"]] == ["session-1", "session-2", "session-3"]
    texts = [step.get("text") for step in told["steps"]]
    # Every message of the record is a step, and every call.
    for item in talk:
        if item["role"] in ("user", "assistant") and item.get("text", "").strip():
            assert item["text"] in texts
    calls = [item for item in talk if item["role"] == "tool_call" and item["tool"] != "notify_user"]
    assert len([step for step in told["steps"] if step["kind"] == "call"]) == len(calls)
    assert [step["kind"] for step in told["steps"]].count("notify") == 1  # the user was away in the third session
    assert told["steps"][0]["kind"] == "load" and told["steps"][-1]["kind"] == "grade" and told["harbor"] is False
    # What arrived before a session stands before what was said in it.
    opened = told["sessions"][1]["first"]
    assert [step["kind"] for step in told["steps"][opened:opened + 3]] == ["open", "arrive", "user"]
    assert "before this session" in told["steps"][opened + 1]["head"]
    # After the first session the page says what the agent was told of the earlier ones.
    assert "told the earlier sessions" in told["steps"][opened]["say"] and "(6 hours and 20 minutes later)" in told["steps"][opened]["text"]


def test_the_page_is_one_file_and_what_was_said_is_never_markup(tmp_path):
    run = waiting(tmp_path)
    lines = (run / "conversation.jsonl").read_text(encoding="utf-8").splitlines()
    cruel = json.loads(lines[-1])
    cruel["text"] = 'Done.</script><script>alert("x")</script><img src=x onerror=alert(1)>'
    (run / "conversation.jsonl").write_text("\n".join(lines[:-1] + [json.dumps(cruel)]) + "\n", encoding="utf-8")
    page = render_page(run)
    assert page.startswith("<!doctype html>") and "<title>Replay of sample</title>" in page
    assert len(re.findall(r"<script\b", page)) == 2 and "<img" not in page  # the page's own two, and nothing a model wrote
    assert not re.findall(r"""(?:src|href)\s*=\s*["']?(?:https?:)?//""", page) and "@import" not in page and "url(" not in page
    embedded = re.search(r'<script type="application/json" id="story">(.*?)</script>', page, re.S).group(1)
    assert json.loads(embedded) == story(run)  # the story is in the page whole, and reads back the same
    assert "{{TASK}}" not in page and "/*STORY*/" not in page


def test_the_report_command_writes_the_page(tmp_path, capsys):
    run = waiting(tmp_path)
    assert main(["report", str(run), "--html"]) == 0
    assert capsys.readouterr().out == render_page(run)
    assert main(["report", str(run), "--html", "--markdown"]) == 2
    assert "name one" in capsys.readouterr().err
