"""The OpenAI tool-calling baseline (baselines/openai-tools/harness.py), run
through `--agent exec:` against a stand-in of the Chat Completions API. No key,
no model."""

from __future__ import annotations

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from pale_user.llm import LLMError
from pale_user.schema import load_task
from pale_user.simulator import Simulator

from pale_runner.harness import CommandAgent
from pale_runner.session import run_task
from pale_runner.timeline import load_world
from pale_runner.verify import verify

from test_agent import SEARCH, UPDATE, view
from test_runner import RUNTIME, TASK, lines
from test_runner import pytestmark as needs_runtime

HARNESS = str(Path(__file__).resolve().parents[2] / "baselines" / "openai-tools" / "harness.py")


class Api:
    """Answers each request with the next prepared reply and keeps the requests."""

    def __init__(self):
        self.replies, self.requests, self.fallback = [], [], None
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))) or b"{}")
                outer.requests.append({"path": self.path, "auth": self.headers.get("Authorization"),
                                       "agent": self.headers.get("User-Agent"), "body": body})
                status, payload = outer.replies.pop(0) if outer.replies else outer.fallback
                raw = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *args):
                pass

        self.httpd = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/v1"
        threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()

    def answer(self, message, finish="stop", usage=None, status=200):
        self.replies.append((status, {"model": "model-x-2026", "choices": [{"message": message, "finish_reason": finish}],
                                      "usage": usage or {"prompt_tokens": 100, "completion_tokens": 10}}))


@pytest.fixture()
def api(monkeypatch):
    server = Api()
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setenv("OPENAI_BASE_URL", server.url)
    yield server
    server.httpd.shutdown()
    server.httpd.server_close()


def calls_to(name, arguments, ident="call-1"):
    return {"role": "assistant", "content": None, "tool_calls": [
        {"id": ident, "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}]}


def test_a_turn_calls_the_tools_with_the_apis_own_tool_calling(api):
    api.answer(calls_to("mail__search", {"query": "Alex"}),
               usage={"prompt_tokens": 120, "completion_tokens": 8, "prompt_tokens_details": {"cached_tokens": 20}})
    api.answer({"role": "assistant", "content": " Nothing from Alex. "})
    made = []
    agent = CommandAgent([sys.executable, HARNESS, "--model", "model-x", "--effort", "low"])
    text = agent.turn(view(tools=[SEARCH, UPDATE]),
                      lambda name, arguments: made.append((name, arguments)) or {"status": "ok", "messages": []})
    assert text == "Nothing from Alex."
    # The call reached the runner under the App's own name.
    assert made == [("mail.search", {"query": "Alex"})]
    first, second = (request["body"] for request in api.requests)
    assert api.requests[0]["path"] == "/v1/chat/completions" and api.requests[0]["auth"] == "Bearer test-key"
    # Its own User-Agent: some firewalls refuse urllib's.
    assert api.requests[0]["agent"] == "pale-infra"
    assert first["model"] == "model-x" and first["reasoning_effort"] == "low" and "max_completion_tokens" not in first
    # The tools, as functions, under the names the MCP server serves them by.
    assert [(t["type"], t["function"]["name"]) for t in first["tools"]] == [
        ("function", "mail__search"), ("function", "calendar__update")]
    assert first["tools"][0]["function"]["parameters"] == SEARCH["inputSchema"]
    # The runner's reference prompt, unchanged; nothing of the harness's own is added.
    assert [m["role"] for m in first["messages"]] == ["system", "user"]
    assert "It is now" in first["messages"][1]["content"]
    # The App's result goes back to the model as the answer to that call.
    back = second["messages"][-1]
    assert back["role"] == "tool" and back["tool_call_id"] == "call-1"
    assert json.loads(back["content"]) == {"status": "ok", "messages": []}
    # What the turn used and who answered, as the API reported it.
    assert agent.usage == {"input_tokens": 200, "cache_read_input_tokens": 20, "output_tokens": 18,
                           "model_requests": 2}
    served = agent.served.to_dict()
    assert served["models"] == ["model-x-2026"] and served["effort"] == "low"
    assert served["program"].startswith("openai-tools-harness ")


def test_arguments_that_are_not_an_object_reach_the_app_as_they_were_and_none_are_none(api):
    for raw in ("not json", "", None):
        call = calls_to("mail__search", {})
        call["tool_calls"][0]["function"]["arguments"] = raw
        api.answer(call)
        api.answer({"role": "assistant", "content": "ok"})
    made = []
    for _ in range(3):
        CommandAgent([sys.executable, HARNESS, "--model", "m"]).turn(
            view(tools=[SEARCH]), lambda name, arguments: made.append(arguments) or {"status": "ok"})
    # Blank or missing arguments are no arguments, as the runner reads them for its own agents.
    assert made == [{"_unreadable_arguments": "not json"}, {}, {}]


def test_a_refusal_of_the_api_or_a_cut_answer_is_a_failure_of_the_turn_not_an_answer(api):
    # A request that failed is tried again, whatever the failure: a relay has answered
    # 404 to a request it answered a moment later. Three tries in all, each reported.
    missing = (404, {"error": {"message": "model not exist", "type": "bad_response_status_code"}})
    api.replies.append(missing)
    api.answer({"role": "assistant", "content": "Done."})
    assert CommandAgent([sys.executable, HARNESS, "--model", "m"]).turn(view(tools=[SEARCH]), lambda n, a: {}) == "Done."
    api.replies += [missing, (500, {"error": "upstream error"}), missing]
    with pytest.raises(LLMError) as failed:
        CommandAgent([sys.executable, HARNESS, "--model", "m"]).turn(view(tools=[SEARCH]), lambda n, a: {})
    assert str(failed.value).endswith(
        "the API failed 3 tries: 404 model not exist; 500 upstream error; 404 model not exist")
    assert len(api.requests) == 5
    # None of these is the model's answer; a cut tool call is not run.
    cases = [({"role": "assistant", "content": "I was about to"}, "length", "cut short"),
             (calls_to("mail__search", {"query": "Al"}), "length", "cut short"),
             ({"role": "assistant", "content": None}, "content_filter", "content filter"),
             ({"role": "assistant", "content": None, "refusal": "I can't help with that."}, "stop", "declined"),
             ({"role": "assistant", "content": "  "}, "stop", "neither text nor a tool call")]
    made = []
    for message, finish, said in cases:
        api.answer(message, finish=finish)
        with pytest.raises(LLMError, match=said):
            CommandAgent([sys.executable, HARNESS, "--model", "m"]).turn(
                view(tools=[SEARCH]), lambda n, a: made.append(n) or {})
    assert made == []


def test_the_key_is_not_in_what_the_harness_quotes(api):
    for _ in range(3):
        api.replies.append((401, {"error": {"message": "bad key test-key"}}))
    with pytest.raises(LLMError) as failed:
        CommandAgent([sys.executable, HARNESS, "--model", "m"]).turn(view(tools=[SEARCH]), lambda n, a: {})
    assert "401" in str(failed.value) and "test-key" not in str(failed.value) and "[key]" in str(failed.value)


def test_without_a_key_the_harness_does_not_start(api, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY")
    with pytest.raises(LLMError, match="OPENAI_API_KEY"):
        CommandAgent([sys.executable, HARNESS, "--model", "m"]).turn(view(tools=[SEARCH]), lambda n, a: {})
    assert api.requests == []


@needs_runtime
def test_a_whole_run_with_the_openai_harness(tmp_path, api):
    api.answer(calls_to("mail__search", {"query": "review"}))
    api.answer({"role": "assistant", "content": "I found the thread."})
    api.fallback = api.replies[-1]  # every later turn of the run is answered the same way
    task = load_task(TASK)
    out = tmp_path / "run"
    result = run_task(task, load_world(TASK, task), CommandAgent([sys.executable, HARNESS, "--model", "model-x"]),
                      Simulator(task), out, RUNTIME, echo=lambda line: None)
    assert result["status"] == "completed" and result["faults"] == []
    assert result["agent"].endswith(" baselines/openai-tools/harness.py --model model-x")
    assert result["served"]["agent"]["models"] == ["model-x-2026"]
    talk = lines(out / "conversation.jsonl")
    assert any(i["role"] == "tool_call" and i["tool"] == "mail.search" for i in talk)
    assert any(i["role"] == "assistant" and i["text"] == "I found the thread." for i in talk)
    assert [problem for check in verify(out) for problem in check.problems] == []
