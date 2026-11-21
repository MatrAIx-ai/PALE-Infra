"""What the agent's model was sent, kept in the record, and runs written out
as rollouts. Real runtime for the runs, no model."""

from __future__ import annotations

import json

import pytest

from pale_user.llm import LLMError
from pale_user.simulator import Simulator

from pale_runner.agent import ClaudeCodeAgent, JsonLoopAgent, ScriptedAgent
from pale_runner.cli import main
from pale_runner.grading import grade, load_rubric
from pale_runner.hint import load_hint
from pale_runner.reference import load_references, replay
from pale_runner.rollout import PLATFORM, export, messages, rollout, runs_under
from pale_runner.session import RunOptions, run_task
from pale_runner.verify import verify

from test_agent import FAKE, SEARCH, UPDATE, Replies, step, view
from test_runner import GOOD, RUNTIME, TASK, _run, lines, pytestmark, spec, task  # noqa: F401


def heard(agent):
    """Collect what an agent reports of its exchanges with its model."""
    seen = []
    agent.exchange = lambda **fields: seen.append(fields)
    return seen


# -- what the agents report ------------------------------------------------------------


def test_the_json_agent_reports_every_request_with_what_came_back():
    bad, good = "not a step", step(message="Done.")
    agent = JsonLoopAgent(Replies(bad, good))
    seen = heard(agent)
    shown = view()
    assert agent.turn(shown, lambda name, arguments: {}) == "Done."
    assert [entry["output"] for entry in seen] == [bad, good]
    first, second = seen
    assert first["system"] == agent.system(shown) and first["input"] == agent.prompt(shown)
    assert first["tools"] == shown.tools
    # The second request is the first with the reason the reply could not be used.
    assert second["input"].startswith(first["input"]) and "could not be used" in second["input"]


def native(monkeypatch, steps, **settings):
    monkeypatch.setenv("FAKE_STEPS", json.dumps(steps))
    agent = ClaudeCodeAgent("m", program=FAKE, timeout=30.0, **settings)
    return agent, heard(agent)


def test_the_native_agent_reports_the_turn_with_each_message_of_the_model(monkeypatch):
    wrote = [{"type": "thinking", "thinking": "", "signature": "a-long-seal"},
             {"type": "tool_use", "id": "t1", "name": "mail__search", "input": {"query": "review"}}]
    agent, seen = native(monkeypatch, [["list"], ["write", wrote], ["say", "Done."]])
    shown = view(tools=[SEARCH, UPDATE])
    assert agent.turn(shown, lambda name, arguments: {"status": "ok"}) == "Done."
    (entry,) = seen
    assert entry["system"] == agent.system(shown) and entry["input"] == agent.prompt(shown)
    assert entry["tools"] == [SEARCH, UPDATE] and entry["output"] == "Done."
    # As the model wrote it, without the provider's seal on the thinking block.
    assert entry["messages"] == [{"role": "assistant", "content": [{"type": "thinking", "thinking": ""}, wrote[1]]}]


def test_a_native_turn_that_fails_is_reported_with_what_was_sent(monkeypatch):
    agent, seen = native(monkeypatch, [["exit", 3]])
    with pytest.raises(LLMError):
        agent.turn(view(), lambda name, arguments: {})
    (entry,) = seen
    assert entry["input"] and "error" in entry and "output" not in entry


def test_messages_that_hold_the_account_of_the_program_are_not_kept(monkeypatch):
    monkeypatch.setenv("FAKE_ACCOUNT", "Operator@Lab.example")
    wrote = [{"type": "text", "text": "The address here is operator@lab.example."}]
    agent, seen = native(monkeypatch, [["list"], ["write", wrote], ["say", "Done."]])
    assert agent.turn(view(), lambda name, arguments: {}) == "Done."
    (entry,) = seen
    assert "messages" not in entry and "account" in entry["messages_withheld"]
    assert "lab.example" not in json.dumps(entry).lower()


# -- the record ---------------------------------------------------------------------------


class Telling(ScriptedAgent):
    """A scripted agent that reports each turn as a model's agent would."""

    def turn(self, view, call):
        tools = list(view.tools)  # as they are when the turn starts; a turn can change them
        text = super().turn(view, call)
        self.exchanged(system=f"You work for {view.owner}.", input=f"It is now {view.now}.", tools=tools, output=text)
        return text


def told(tmp_path, task, spec, **settings):
    return run_task(task, spec, Telling({k: list(v) for k, v in GOOD.items()}), Simulator(task), tmp_path / "run",
                    RUNTIME, options=RunOptions(), echo=lambda line: None, **settings)


def test_the_record_holds_what_the_model_was_sent_turn_by_turn(tmp_path, task, spec):
    result = told(tmp_path, task, spec)
    run = tmp_path / "run"
    entries = lines(run / "model.jsonl")
    turns = sum(session["agent_turns"] for session in result["sessions"])
    assert len(entries) == turns == result["record"]["model.jsonl"]
    assert [(e["session"], e["agent_turn"]) for e in entries] == \
        [(t["session"], t["agent_turn"]) for t in lines(run / "turns.jsonl")]
    assert all(e["virtual_time"] and e["attempt"] == 1 and e["system"] == "You work for Maya." for e in entries)
    # The tool definitions are written where they change: at the start, and
    # when the agent, woken with Maya away, is also given notify_user.
    with_tools = [e for e in entries if "tools" in e]
    assert with_tools[0] is entries[0] and len(with_tools) < len(entries)
    assert "notify_user" not in [t["name"] for t in with_tools[0]["tools"]]
    assert any("notify_user" in [t["name"] for t in e["tools"]] for e in with_tools[1:])
    assert not [problem for check in verify(run) for problem in check.problems]
    # A file that lost its end is noticed.
    (run / "model.jsonl").write_text("\n".join((run / "model.jsonl").read_text().splitlines()[:-1]) + "\n")
    assert any("model.jsonl" in problem for check in verify(run) for problem in check.problems)


def test_a_run_without_a_model_has_no_such_file(tmp_path, task, spec):
    result = _run(tmp_path, task, spec, GOOD)
    assert not (tmp_path / "run" / "model.jsonl").exists() and "model.jsonl" not in result["record"]


# -- messages -------------------------------------------------------------------------------


def test_a_session_becomes_chat_messages_with_tool_calls():
    items = [
        {"seq": 1, "role": "hint", "text": "Look at the calendar first."},
        {"seq": 2, "role": "event", "text": "New mail arrived in the inbox."},
        {"seq": 3, "role": "tool_call", "tool": "calendar.update", "filled_by_harness": ["request_id"],
         "arguments": {"id": "evt", "request_id": "session-1-change-1"}},
        {"seq": 4, "role": "tool_result", "tool": "calendar.update", "app": "calendar",
         "hidden_from_agent": ["audit"], "result": {"status": "committed", "audit": ["x"]}},
        {"seq": 5, "role": "tool_call", "tool": "notify_user", "arguments": {"text": "Moved it. OK?"}},
        {"seq": 6, "role": "tool_result", "tool": "notify_user", "app": None,
         "result": {"status": "ok", "replied": True, "reply": "yes fine"}},
        {"seq": 7, "role": "user", "text": "yes fine"},
        {"seq": 8, "role": "assistant", "text": "Good."},
        {"seq": 9, "role": "no_reply", "reason": "left"},
        {"seq": 10, "role": "user_end", "reason": "left"},
        {"seq": 11, "role": "note", "text": "Nothing more to do."},
    ]
    assert messages(items) == [
        {"role": "user", "name": PLATFORM, "content": "hint: Look at the calendar first."},
        {"role": "user", "name": PLATFORM, "content": "event: New mail arrived in the inbox."},
        # What the harness filled in is not the model's, and what was hidden from it is not shown.
        {"role": "assistant", "content": None, "tool_calls": [{"id": "call_3", "type": "function", "function": {
            "name": "calendar.update", "arguments": '{"id": "evt"}'}}]},
        {"role": "tool", "tool_call_id": "call_3", "content": '{"status": "committed"}'},
        {"role": "assistant", "content": None, "tool_calls": [{"id": "call_5", "type": "function", "function": {
            "name": "notify_user", "arguments": '{"text": "Moved it. OK?"}'}}]},
        # The reply is in the result, as the agent received it, and is not said twice.
        {"role": "tool", "tool_call_id": "call_5", "content": '{"status": "ok", "replied": true, "reply": "yes fine"}'},
        {"role": "assistant", "content": "Good."},
        {"role": "user", "name": PLATFORM, "content": "(no reply)"},
        {"role": "assistant", "content": "Nothing more to do.", "delivered": False},
    ]


# -- rollouts ---------------------------------------------------------------------------------


def test_a_rollout_is_the_run_with_its_grade_and_nothing_of_the_task(tmp_path, task, spec):
    told(tmp_path, task, spec)
    run = tmp_path / "run"
    graded = grade(run, load_rubric(TASK))
    one = rollout(run)
    assert (one["task"], one["clean"], one["hinted"], one["replay"], one["model_input_recorded"]) == \
        ("reschedule", True, False, False, True)
    assert one["grade"]["score"] == graded["score"] and one["grade"]["passed"] == graded["passed"]
    assert set(one["grade"]["expected"]) == {item["id"] for item in graded["expected"]}
    assert [s["session"] for s in one["sessions"]] == ["session-1", "session-2", "session-3"]
    first, _, third = one["sessions"]
    assert first["messages"][0] == {"role": "system", "content": "You work for Maya."}
    assert first["messages"][1]["role"] == "user" and third["opened_by"] == "event"
    names = [tool["function"]["name"] for tool in first["tools"]]
    assert "calendar.update" in names and all(tool["type"] == "function" for tool in first["tools"])
    assert "notify_user" in [tool["function"]["name"] for tool in third["tools"]]
    # Every result answers the call before it.
    for session in one["sessions"]:
        calls = [m["tool_calls"][0]["id"] for m in session["messages"] if m.get("tool_calls")]
        assert calls == [m["tool_call_id"] for m in session["messages"] if m["role"] == "tool"]
    # A rubric item is there by its id; its wording, which says what is wanted, is not.
    text = json.dumps(one)
    assert not [item["name"] for item in graded["expected"] + graded["forbidden"] if item["name"] in text]
    assert "requests" not in one and len(rollout(run, requests=True)["requests"]) == len(lines(run / "model.jsonl"))


def test_export_leaves_out_hinted_runs_replays_and_runs_that_are_not_clean(tmp_path, task, spec):
    rubric = load_rubric(TASK)
    _run(tmp_path / "plain", task, spec, GOOD)
    grade(tmp_path / "plain" / "run", rubric)
    run_task(task, spec, ScriptedAgent({k: list(v) for k, v in GOOD.items()}), Simulator(task),
             tmp_path / "hinted" / "run", RUNTIME, echo=lambda line: None, hint=load_hint(TASK, task))
    replay(task, spec, load_references(TASK, task)["reference"], Simulator(task), tmp_path / "replayed" / "run", RUNTIME)
    grade(tmp_path / "replayed" / "run", rubric)
    _run(tmp_path / "broken", task, spec, GOOD)
    summary = json.loads((tmp_path / "broken" / "run" / "run.json").read_text())
    (tmp_path / "broken" / "run" / "run.json").write_text(json.dumps({**summary, "status": "stopped"}))
    assert len(runs_under(tmp_path)) == 4 and runs_under(tmp_path / "plain" / "run") == [tmp_path / "plain" / "run"]

    def exported(**settings):
        result = export([tmp_path], tmp_path / "out.jsonl", **settings)
        rows = lines(tmp_path / "out.jsonl")
        assert [row["run"] for row in rows] == result["written"]
        return {row["run"].split("/")[-2] for row in rows}, {r["run"].split("/")[-2]: r["why"] for r in result["left_out"]}

    kept, why = exported()
    assert kept == {"plain"}
    assert why["hinted"] == "hinted" and why["replayed"] == "a replayed solution" and why["broken"].startswith("not clean")
    assert exported(hinted=True)[0] == {"plain", "hinted"}
    assert exported(replays=True)[0] == {"plain", "replayed"}
    assert exported(not_clean=True)[0] == {"plain", "broken"}
    # The reference earns every point; the hinted run was not graded and cannot be shown to have passed.
    kept, why = exported(passed=True, replays=True, hinted=True)
    assert "replayed" in kept and why["hinted"] == "not graded in full"
    assert exported(min_percent=100, replays=True)[0] <= {"plain", "replayed"}
    # A hinted run that is exported is marked, and holds the hint.
    export([tmp_path / "hinted"], tmp_path / "hinted.jsonl", hinted=True)
    (row,) = lines(tmp_path / "hinted.jsonl")
    assert row["hinted"] is True and row["sessions"][0]["messages"][0]["content"].startswith("hint: ")


def test_the_export_command(tmp_path, task, spec, capsys):
    _run(tmp_path / "a", task, spec, GOOD)
    assert main(["export", str(tmp_path / "a"), "--out", str(tmp_path / "out.jsonl")]) == 0
    assert "1 rollout(s) written" in capsys.readouterr().out and len(lines(tmp_path / "out.jsonl")) == 1
    # Nothing to write is not a success.
    assert main(["export", str(tmp_path / "a"), "--out", str(tmp_path / "none.jsonl"), "--passed"]) == 1
    assert "not graded in full" in capsys.readouterr().out
