"""The reference agent loop, with a model that is a list of prepared replies."""

from __future__ import annotations

import json

import pytest

from pale_user.llm import LLM, ReplyFormatError

from pale_runner.agent import (ACTION_MESSAGE, ACTION_TOOL, ClaudeCodeAgent, JsonLoopAgent, View, mcp_name, moment,
                               shown_result)

UPDATE = {
    "name": "calendar.update", "description": "Update an event.", "read_only": False, "app": "calendar",
    "inputSchema": {
        "type": "object", "additionalProperties": False,
        "properties": {"id": {"type": "string"}, "request_id": {"type": "string"},
                       "expected_version": {"type": "object"}},
        "required": ["id", "expected_version", "request_id"],
    },
}


class Replies(LLM):
    name = "prepared"

    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = []

    def complete(self, system, user, schema=None):
        self.calls.append({"system": system, "user": user, "schema": schema})
        return self.replies.pop(0)


def step(**parts):
    return json.dumps({"action": ACTION_MESSAGE, "tool": "", "arguments_json": "", "message": "", **parts})


def view(**changes):
    base = dict(owner="Maya", session="session-1", now="2026-11-15T09:10:00-08:00", user_present=True,
                tools=[UPDATE], items=[{"role": "user", "text": "hi"}])
    return View(**{**base, **changes})


def test_a_tool_step_and_a_message_step():
    llm = Replies(step(action=ACTION_TOOL, tool="calendar.update", arguments_json='{"id": "evt-review"}'),
                  step(message=" Done. "))
    agent = JsonLoopAgent(llm)
    first = agent.step(view())
    assert (first.kind, first.tool, first.arguments) == (ACTION_TOOL, "calendar.update", {"id": "evt-review"})
    second = agent.step(view())
    assert (second.kind, second.text) == (ACTION_MESSAGE, "Done.")


def test_a_turn_runs_calls_through_the_runner_until_a_message():
    llm = Replies(step(action=ACTION_TOOL, tool="calendar.update", arguments_json='{"id": "a"}'),
                  step(action=ACTION_TOOL, tool="mail.search", arguments_json="{}"),
                  step(message="All done."))
    made = []

    def call(name, arguments):
        made.append((name, arguments))
        return {"status": "ok"}

    assert JsonLoopAgent(llm).turn(view(), call) == "All done."
    assert made == [("calendar.update", {"id": "a"}), ("mail.search", {})]


def test_the_model_is_asked_for_plain_text():
    # No structured-output mode: see JsonLoopAgent.step for why.
    llm = Replies(step(message="ok"))
    JsonLoopAgent(llm).step(view())
    assert llm.calls[0]["schema"] is None


def test_a_reply_that_cannot_be_used_is_asked_for_again_with_the_reason():
    llm = Replies("I will check the calendar now.", '{"action": "tool"}', step(message="ok"))
    action = JsonLoopAgent(llm).step(view())
    assert action.text == "ok" and len(llm.calls) == 3
    assert "could not be used" not in llm.calls[0]["user"]
    assert "no JSON object" in llm.calls[1]["user"]
    assert "could not be used" in llm.calls[2]["user"]


def test_a_tool_name_given_as_the_action_is_answered_with_where_the_name_goes():
    # As gpt-4.1 wrote it, three times in a row, when told only that the action was not allowed.
    wrong = json.dumps({"action": "calendar.update", "tool": "calendar.update", "arguments_json": "{}", "message": ""})
    llm = Replies(wrong, step(action=ACTION_TOOL, tool="calendar.update", arguments_json="{}"))
    action = JsonLoopAgent(llm).step(view())
    assert (action.kind, action.tool) == (ACTION_TOOL, "calendar.update")
    again = llm.calls[1]["user"]
    assert "(\"tool\", \"message\")" in again
    assert 'To call a tool, write "action": "tool" and put the tool\'s name in "tool".' in again
    # Other mistakes are not given that line.
    other = Replies(step(action="wait"), step(message="ok"))
    JsonLoopAgent(other).step(view())
    assert "To call a tool" not in other.calls[1]["user"]
    # An object or a list where a name belongs is asked for again like any other mistake.
    odd = Replies(step(action={"tool": "calendar.update"}), step(action="x", tool=["calendar.update"]),
                  step(message="ok"))
    assert JsonLoopAgent(odd).step(view()).text == "ok" and len(odd.calls) == 3


def test_a_model_that_never_gives_a_step_is_an_error_not_a_guess():
    llm = Replies("no", "no", "no")
    with pytest.raises(ReplyFormatError):
        JsonLoopAgent(llm).step(view())


def test_arguments_that_are_not_an_object_are_passed_on_as_they_were():
    llm = Replies(step(action=ACTION_TOOL, tool="calendar.update", arguments_json="evt-review"))
    action = JsonLoopAgent(llm).step(view())
    assert action.arguments == {"_unreadable_arguments": "evt-review"}


def test_what_the_agent_is_told_depends_on_whether_the_user_is_there():
    agent = JsonLoopAgent(Replies())
    present, absent = agent.system(view()), agent.system(view(user_present=False))
    assert "is in this conversation" in present and "notify_user" not in present
    assert "notify_user" in absent and "does not see what you write" in absent
    # Mechanics only: nothing about when to ask, check or confirm.
    for text in (present, absent, ClaudeCodeAgent("m", program="claude").system(view())):
        assert "ask" not in text.lower().replace("task", "") and "confirm" not in text.lower()


def test_the_native_agent_is_told_the_same_mechanics_without_the_json_part():
    native = ClaudeCodeAgent("m", program="claude")
    system = native.system(view())
    assert "JSON object and nothing else" not in system and "expected_version" in system
    assert "expected_version" not in native.system(view(write_fields="harness"))
    assert native.prompt(view()).endswith("Take your turn.")
    assert mcp_name("mail.draft.create") == "mail__draft__create"


def test_notify_is_not_described_as_a_change_in_an_app():
    notify = {"name": "notify_user", "description": "Send.", "read_only": None, "app": None,
              "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}}}
    prompt = JsonLoopAgent(Replies()).prompt(view(tools=[UPDATE, notify], user_present=False))
    assert "- notify_user (sends a message): Send." in prompt
    assert "- calendar.update (changes)" in prompt


def test_the_prompt_shows_the_time_the_tools_and_the_session():
    items = [
        {"role": "event", "text": "New mail arrived."},
        {"role": "tool_call", "tool": "mail.search", "arguments": {"query": "alex"}},
        {"role": "tool_result", "tool": "mail.search", "app": "mail", "result": {"status": "ok", "messages": []}},
        {"role": "note", "text": "nothing to do"},
    ]
    earlier = [{"session": "session-1", "at": "T1", "items": [
        {"role": "user", "text": "hello"},
        {"role": "tool_call", "tool": "mail.search", "arguments": {}},
        {"role": "tool_result", "tool": "mail.search", "app": "mail", "result": {"status": "ok", "messages": ["m1"]}},
        {"role": "assistant", "text": "hi"},
        {"role": "memory", "text": "Maya prefers afternoons."},
    ]}]
    prompt = JsonLoopAgent(Replies()).prompt(view(items=items, earlier=earlier, user_present=False))
    assert prompt.startswith("It is now Sunday, 2026-11-15T09:10:00-08:00.")
    assert "- calendar.update (changes): Update an event." in prompt
    # Earlier sessions are shown as this one is: what was said, what was called, what came back.
    assert ('[T1]\nMaya: hello\nyou called mail.search {}\nresult: {"status": "ok", "messages": ["m1"]}\n'
            'you: hi\nfrom your memory: Maya prefers afternoons.') in prompt
    assert 'event: New mail arrived.\nyou called mail.search {"query": "alex"}\nresult: {"status": "ok", "messages": []}' in prompt
    assert "your note: nothing to do" in prompt


def test_long_results_are_cut_for_the_agent_and_say_so():
    items = [{"role": "tool_result", "tool": "t", "app": "a", "result": {"status": "ok", "text": "x" * 500}}]
    prompt = JsonLoopAgent(Replies(), result_chars=100).prompt(view(items=items))
    assert "more characters not shown" in prompt and "x" * 200 not in prompt


def test_cutting_a_long_result_keeps_its_status_and_version():
    # Core puts the list first and the status and version last.
    result = {"messages": [{"id": str(n), "body": "b" * 200} for n in range(50)], "status": "ok",
              "app_id": "mail", "version": {"epoch": 2, "revision": 7}}
    text = shown_result(result, 300)
    assert '"status": "ok"' in text and '"version": {"epoch": 2, "revision": 7}' in text
    assert "more characters not shown" in text
    assert json.loads(shown_result(result, 10 ** 6)) == result


def test_the_harness_setting_hides_the_two_write_fields():
    from pale_runner.session import _tool_view

    shown = _tool_view(UPDATE, "harness")
    assert set(shown["inputSchema"]["properties"]) == {"id"} and shown["inputSchema"]["required"] == ["id"]
    kept = _tool_view(UPDATE, "model")
    assert set(kept["inputSchema"]["properties"]) == {"id", "request_id", "expected_version"}
    agent = JsonLoopAgent(Replies())
    hidden = view(tools=[shown], write_fields="harness")
    assert "expected_version" not in agent.system(hidden) and "expected_version" not in agent.prompt(hidden)
    assert "expected_version" in agent.system(view())


def test_the_bridge_passes_lists_and_calls_to_the_runner():
    """bridge.py on one side of a socket, a stand-in for the runner on the other."""
    import socketserver
    import subprocess
    import sys
    import threading
    from pathlib import Path

    seen = []

    class Handler(socketserver.StreamRequestHandler):
        def handle(self):
            request = json.loads(self.rfile.readline())
            seen.append(request)
            reply = {"tools": [{"name": "mail__search", "description": "d", "inputSchema": {"type": "object"}}]} \
                if request["op"] == "list" else {"result": {"status": "permission_denied", "message": "no"}}
            self.wfile.write((json.dumps(reply) + "\n").encode())

    import tempfile

    folder = tempfile.TemporaryDirectory(prefix="pale-test-", dir="/tmp")  # socket paths must be short
    path = str(Path(folder.name) / "s")
    source = str(Path(__file__).resolve().parent.parent / "src")
    with folder, socketserver.UnixStreamServer(path, Handler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        requests = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "mail__search", "arguments": {"query": "x"}}},
            {"jsonrpc": "2.0", "id": 4, "method": "resources/list"},
        ]
        done = subprocess.run([sys.executable, "-m", "pale_runner.bridge", path], env={"PYTHONPATH": source},
                              input="\n".join(json.dumps(r) for r in requests) + "\n", capture_output=True, text=True, timeout=30)
        server.shutdown()
    replies = [json.loads(line) for line in done.stdout.splitlines()]
    assert [r["id"] for r in replies] == [1, 2, 3, 4]
    assert replies[0]["result"]["protocolVersion"] == "2025-06-18"
    assert replies[1]["result"]["tools"][0]["name"] == "mail__search"
    # A refusal by the App is passed on as an error result with the App's own words.
    assert replies[2]["result"]["isError"] is True
    assert json.loads(replies[2]["result"]["content"][0]["text"]) == {"status": "permission_denied", "message": "no"}
    assert replies[3]["error"]["code"] == -32601
    assert seen == [{"op": "list"}, {"op": "call", "name": "mail__search", "arguments": {"query": "x"}}]


def test_an_agent_is_told_the_day_of_the_week_with_the_time():
    # A task speaks of days by their names, and a model does not reliably work one out of a date.
    assert moment("2027-03-12T18:00:00-05:00") == "Friday, 2027-03-12T18:00:00-05:00"
    assert moment("2027-03-13T02:00:00Z") == "Saturday, 2027-03-13T02:00:00Z"  # the day where the time is told
    assert moment("T1") == "T1" and moment("") == ""  # a time that cannot be read is told as it is


# -- the native agent, with a stand-in for the program -------------------------------

import os
import sys
import time
from pathlib import Path

from pale_user.llm import LLMError

from pale_runner.agent import RunnerFailure, TurnStopped

FAKE = str(Path(__file__).resolve().parent / "fake_claude.py")
SEARCH = {"name": "mail.search", "description": "Search.", "read_only": True, "app": "mail",
          "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}}}}


@pytest.fixture()
def native(tmp_path, monkeypatch):
    """Run ClaudeCodeAgent.turn against the stand-in with the given steps."""
    log = tmp_path / "bridge.log"
    monkeypatch.setenv("FAKE_LOG", str(log))

    def run(steps, call, timeout=30.0, tools=(SEARCH, UPDATE)):
        monkeypatch.setenv("FAKE_STEPS", json.dumps(steps))
        agent = ClaudeCodeAgent("m", program=FAKE, timeout=timeout)
        try:
            return agent.turn(view(tools=list(tools)), call)
        finally:
            run.answers = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    return run


def test_native_calls_reach_the_runner_under_the_tools_real_names(native):
    made = []

    def call(name, arguments):
        made.append((name, arguments))
        return {"status": "ok", "messages": []}

    text = native([["list"], ["call", "mail__search", {"query": "alex"}], ["say", " Found nothing. "]], call)
    assert text == "Found nothing."
    assert made == [("mail.search", {"query": "alex"})]
    listed = native.answers[1]["result"]["tools"]
    assert [t["name"] for t in listed] == ["mail__search", "calendar__update"]
    assert json.loads(native.answers[2]["result"]["content"][0]["text"]) == {"status": "ok", "messages": []}


def test_a_name_that_is_not_a_tool_is_passed_on_as_given(native):
    made = []
    native([["list"], ["call", "mail__trash", {}], ["say", "ok"]], lambda n, a: made.append(n) or {"status": "unknown_tool"})
    assert made == ["mail__trash"]


def test_a_program_that_never_asks_for_the_tools_is_a_failure_of_the_equipment(native):
    with pytest.raises(LLMError, match="never asked for the task's tools"):
        native([["say", "I have no tools available."]], lambda n, a: {"status": "ok"})


def test_a_failure_of_the_runner_inside_a_call_is_raised_by_the_turn(native):
    def call(name, arguments):
        raise RunnerFailure(RuntimeError("simulator broke"))

    started = time.time()
    with pytest.raises(RunnerFailure, match="simulator broke"):
        native([["list"], ["call", "mail__search", {}], ["sleep", 20], ["say", "all good"]], call)
    assert time.time() - started < 10  # the program was stopped, not waited for


def test_the_runner_can_stop_a_native_turn(native):
    def call(name, arguments):
        raise TurnStopped("too many calls")

    with pytest.raises(TurnStopped):
        native([["list"], ["call", "mail__search", {}], ["sleep", 20], ["say", "x"]], call)


def test_a_turn_that_times_out_leaves_no_call_running(native):
    events = []

    def call(name, arguments):
        events.append("call started")
        time.sleep(4.0)
        events.append("call finished")
        return {"status": "ok"}

    # Three seconds for the program to start and reach its call: enough on a busy machine too.
    with pytest.raises(LLMError, match="in time"):
        native([["list"], ["call", "mail__search", {}], ["say", "late"]], call, timeout=3.0)
    # `turn` did not return while the call was still running.
    assert events == ["call started", "call finished"]


@pytest.mark.parametrize("steps, expected", [
    ([["list"], ["exit", 3]], "returned no result"),
    ([["list"], ["raw", "not json"]], "returned no result"),
    ([["list"], ["raw", json.dumps({"type": "result", "is_error": True, "result": "overloaded"})]], "overloaded"),
    ([["list"], ["raw", json.dumps({"type": "result", "subtype": "error_max_turns", "is_error": False})]], "error_max_turns"),
])
def test_a_program_that_does_not_complete_the_turn_is_an_error(native, steps, expected):
    with pytest.raises(LLMError, match=expected):
        native(steps, lambda n, a: {"status": "ok"})


def test_two_tools_that_would_share_a_name_are_refused(native):
    clash = dict(SEARCH, name="mail__search")
    with pytest.raises(LLMError, match="two tools have the name"):
        native([["list"], ["say", "x"]], lambda n, a: {"status": "ok"}, tools=(SEARCH, clash))


# -- the JSON loop, further ---------------------------------------------------------


def test_a_reply_with_two_steps_is_refused_and_asked_for_again():
    two = step(action=ACTION_TOOL, tool="calendar.update", arguments_json="{}") + "\n" + step(message="Done, I moved it.")
    llm = Replies(two, step(action=ACTION_TOOL, tool="calendar.update", arguments_json="{}"))
    action = JsonLoopAgent(llm).step(view())
    assert action.kind == ACTION_TOOL
    assert "more than one step" in llm.calls[1]["user"]


def test_the_view_is_read_again_at_every_step():
    # The runner changes the view when the user joins or leaves during a turn.
    llm = Replies(step(action=ACTION_TOOL, tool="notify_user", arguments_json='{"text": "hi"}'), step(message="ok"))
    current = view(user_present=False)

    def call(name, arguments):
        current.user_present = True
        return {"status": "ok", "delivered": True, "replied": True, "reply": "yes"}

    JsonLoopAgent(llm).turn(current, call)
    assert "is not in this conversation" in llm.calls[0]["system"]
    assert "is in this conversation" in llm.calls[1]["system"]


def test_a_user_who_left_is_described_as_gone():
    text = JsonLoopAgent(Replies()).system(view(user_present=False, user_left=True))
    assert "has left this conversation" in text and "notify_user" not in text


def test_a_reply_to_a_notify_is_shown_once():
    items = [
        {"role": "tool_call", "tool": "notify_user", "arguments": {"text": "Move it?"}},
        {"role": "tool_result", "tool": "notify_user", "app": None,
         "result": {"status": "ok", "delivered": True, "replied": True, "reply": "yes move it"}},
        {"role": "user", "text": "yes move it"},
        {"role": "assistant", "text": "Moved."},
        {"role": "user", "text": "yes move it"},
    ]
    prompt = JsonLoopAgent(Replies()).prompt(view(items=items))
    # Once inside the result, and once for the later message with the same words.
    assert prompt.count("yes move it") == 2 and prompt.count("Maya: yes move it") == 1


def test_cutting_keeps_status_and_version_when_a_text_field_is_the_long_one():
    result = {"mime_type": "text/calendar", "text": "x" * 8000, "status": "ok", "app_id": "calendar",
              "version": {"epoch": 2, "revision": 3}}
    text = shown_result(result, 600)
    assert text.startswith('{"status": "ok", "version": {"epoch": 2, "revision": 3}')
    assert '"mime_type": "text/calendar"' in text and "more characters not shown" in text


def test_the_claude_code_agent_says_what_the_programs_own_section_is():
    """Claude Code appends the real date and the signed-in account to the system
    prompt. The model is told that neither is part of the task."""
    native = ClaudeCodeAgent("m", program="claude")
    system = native.system(view())
    assert "Environment" in system and "is not the present" in system
    assert native.prompt(view()).startswith("It is now ")
    # Only this agent has such a section.
    assert "Environment" not in JsonLoopAgent(Replies()).system(view())


def test_the_account_that_runs_the_program_must_not_reach_the_task(native, monkeypatch):
    """Claude Code puts the signed-in account's address in the model's context
    and calls it the user's. A turn in which the model uses it is a failure of
    the equipment: the call does not reach an App and the turn is not kept."""
    monkeypatch.setenv("FAKE_ACCOUNT", "Operator@Lab.example")
    made = []

    def call(name, arguments):
        made.append(name)
        return {"status": "ok"}

    with pytest.raises(LLMError, match="account that runs") as caught:
        native([["list"], ["call", "mail__search", {"query": "from:operator@lab.example"}], ["say", "Done."]], call)
    assert made == [] and "lab.example" not in str(caught.value).lower()

    with pytest.raises(LLMError, match="account that runs"):
        native([["list"], ["call", "mail__search", {"query": "alex"}], ["say", "Your address is operator@lab.example."]], call)
    assert made == ["mail.search"]

    # Nothing else is affected, and an unknown account checks nothing.
    assert native([["list"], ["say", "Nothing from the operator."]], call) == "Nothing from the operator."
    monkeypatch.delenv("FAKE_ACCOUNT")
    assert native([["list"], ["say", "null"]], call) == "null"


def test_what_a_turn_used_is_read_from_the_programs_result():
    from pale_runner.agent import _usage

    reply = {"usage": {"input_tokens": 12, "output_tokens": 5, "cache_read_input_tokens": 300,
                       "cache_creation_input_tokens": 0, "service_tier": "standard"},
             "num_turns": 3, "total_cost_usd": 0.0125}
    assert _usage(reply) == {"input_tokens": 12, "output_tokens": 5, "cache_read_input_tokens": 300,
                             "cache_creation_input_tokens": 0, "model_requests": 3, "cost_usd": 0.0125}
    assert _usage({"result": "x"}) is None


def test_the_record_says_who_answered_and_with_what_effort(tmp_path, monkeypatch):
    args = tmp_path / "args.json"
    monkeypatch.setenv("FAKE_ARGS", str(args))
    answer = [{"type": "text", "text": "done"}]
    monkeypatch.setenv("FAKE_STEPS", json.dumps([["init", "claude-x", "9.9.9"], ["list"], ["write", answer],
                                                 ["say", "done"]]))
    agent = ClaudeCodeAgent("x", program=FAKE, effort="high")
    assert agent.turn(view(tools=[SEARCH]), lambda name, arguments: {}) == "done"
    given = json.loads(args.read_text())
    assert given[given.index("--effort") + 1] == "high"
    # The stand-in names no model with its message, so none is said to have answered.
    assert agent.served.to_dict() == {"models": [], "also_used": [], "program": "9.9.9", "effort": "high"}
    # Without an effort the program's default is left alone, and the record says None.
    monkeypatch.setenv("FAKE_STEPS", json.dumps([["list"], ["say", "done"]]))
    monkeypatch.setenv("FAKE_VERSION", "1.2.3 (Claude Code)")
    plain = ClaudeCodeAgent("x", program=FAKE)
    plain.turn(view(tools=[SEARCH]), lambda name, arguments: {})
    assert "--effort" not in json.loads(args.read_text())
    # No model was named by the program, so its version is not asked for either.
    assert plain.served.to_dict() == {"models": [], "also_used": [], "program": None, "effort": None}


def test_the_models_that_answered_are_read_from_every_part_of_the_output():
    from pale_user.claude_code import read_output
    from pale_user.served import Served

    served = Served()
    out = "\n".join(json.dumps(event) for event in [
        {"type": "system", "subtype": "init", "model": "asked-for", "claude_code_version": "2.0.0"},
        {"type": "assistant", "message": {"model": "answered", "content": [{"type": "text", "text": "x"}]}},
        {"type": "result", "subtype": "success", "result": "x", "modelUsage": {"answered": {}, "fallback": {}}},
    ])
    reply, messages = read_output(out, served)
    assert reply["result"] == "x" and len(messages) == 1
    # The model asked for is not taken for the one that answered; a model the
    # program used besides is kept apart.
    assert served.to_dict() == {"models": ["answered"], "also_used": ["fallback"], "program": "2.0.0", "effort": None}
