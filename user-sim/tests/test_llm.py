"""Model access: request shapes, reply parsing and failure handling.

A small HTTP server on localhost stands in for each provider. These tests
show that the requests have the documented shape and that replies and errors
are handled; they do not show that a real provider accepts them.
"""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from pale_user import llm as L
from pale_user.cli import main
from pale_user.understand import _schema

SCHEMA = {
    "type": "object",
    "properties": {"ok": {"type": "boolean"}, "word": {"type": "string"}},
    "required": ["ok", "word"],
    "additionalProperties": False,
}
GOOD = json.dumps({"ok": True, "word": "ready"})
SAMPLE = str(Path(__file__).resolve().parents[2] / "fixtures" / "draft-layout" / "family-dinner")


class Server:
    """Replays queued (status, body, headers) replies and records requests."""

    def __init__(self):
        self.replies = []
        self.requests = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length) or b"{}")
                outer.requests.append({"path": self.path, "headers": self.headers, "body": body})
                status, payload, headers = outer.replies.pop(0)
                raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
                self.send_response(status)
                for key, value in (headers or {}).items():
                    self.send_header(key, value)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *args):
                pass

        self.httpd = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(
            target=self.httpd.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
        ).start()

    def queue(self, status, payload, headers=None):
        self.replies.append((status, payload, headers))

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def server():
    s = Server()
    yield s
    s.close()


def chat_reply(content, finish="stop", **message):
    return {"choices": [{"finish_reason": finish, "message": {"role": "assistant", "content": content, **message}}]}


def compatible(server, **env):
    settings = L.resolve_settings(
        "openai-compatible:qwen2.5:14b", {L.ENV_BASE_URL: server.url + "/v1", **env}
    )
    return L.ChatCompletionsLLM(settings, sleep=lambda s: None)


# ---- names and settings ---------------------------------------------------


def test_model_name_keeps_colons_and_accepts_aliases():
    assert L.parse_spec("local:qwen2.5:14b") == (L.COMPATIBLE, "qwen2.5:14b")
    assert L.parse_spec("Claude:some-model") == (L.ANTHROPIC, "some-model")
    assert L.parse_spec("google:some-model") == (L.GEMINI, "some-model")
    for bad in ("some-model", "openai:", "nobody:model"):
        with pytest.raises(L.LLMError):
            L.parse_spec(bad)


def test_missing_settings_name_the_variable():
    cases = {
        "openai:m": "OPENAI_API_KEY",
        "gemini:m": "GEMINI_API_KEY",
        "openai-compatible:m": L.ENV_BASE_URL,
        "": L.ENV_MODEL,
    }
    for spec, variable in cases.items():
        with pytest.raises(L.LLMError, match=variable):
            L.resolve_settings(spec, {})
    assert L.resolve_settings("gemini:m", {"GOOGLE_API_KEY": "k"}).api_key == "k"
    assert L.resolve_settings("", {L.ENV_MODEL: "openai:m", "OPENAI_API_KEY": "k"}).model == "m"


def test_key_is_not_shown_when_settings_are_printed():
    settings = L.resolve_settings("openai:m", {"OPENAI_API_KEY": "sk-secret"})
    assert "sk-secret" not in repr(settings)


# ---- structured replies ---------------------------------------------------


def test_json_is_found_inside_fences_reasoning_and_prose():
    assert L.extract_json("```json\n" + GOOD + "\n```") == {"ok": True, "word": "ready"}
    assert L.extract_json("<think>hmm {not json}</think>\n" + GOOD)["word"] == "ready"
    assert L.extract_json("Here you go: " + GOOD + " Hope that helps.")["ok"] is True
    with pytest.raises(L.ReplyFormatError):
        L.extract_json("no json here")
    # A stray brace before the object, and reasoning whose opening tag is missing.
    assert L.extract_json("Using the format {thought, action}:\n" + GOOD)["ok"] is True
    assert L.extract_json("it should be {ok, word}\n</think>\n" + GOOD)["word"] == "ready"
    # Clean JSON is taken as is: nothing inside its strings is removed.
    kept = L.extract_json('{"ok": true, "word": "use <think>a</think> tags"}')
    assert kept["word"] == "use <think>a</think> tags"


def test_reply_is_checked_against_the_schema():
    assert L.schema_problems({"ok": True, "word": "x"}, SCHEMA) == []
    assert L.schema_problems({"ok": "yes", "word": "x"}, SCHEMA)
    assert L.schema_problems({"ok": True}, SCHEMA)
    assert L.schema_problems({"ok": True, "word": "x", "extra": 1}, SCHEMA)
    listed = {"type": "array", "items": {"type": "string", "enum": ["a", "b"]}}
    assert L.schema_problems(["a", "c"], listed)


def test_a_value_outside_an_enum_is_told_with_the_values_that_are_allowed():
    # The reason goes back to the model on its next try; naming the values lets it correct itself.
    assert L.schema_problems("mail.search", {"type": "string", "enum": ["tool", "message"]}) == [
        "$: 'mail.search' is not one of the allowed values (\"tool\", \"message\")"]


def test_own_schemas_pass_strict_providers():
    assert L.strict_problems(_schema(["a"], ["b"], ["c"])) == []
    assert L.strict_problems(L._CHECK_SCHEMA) == []
    assert L.strict_problems({"type": "object", "properties": {"a": {"type": "string"}}})


# ---- Chat Completions: OpenAI and self-hosted servers ----------------------


def test_self_hosted_request_shape(server):
    server.queue(200, chat_reply(GOOD))
    assert L.complete_json(compatible(server), "be brief", "hello", SCHEMA)["word"] == "ready"
    request = server.requests[0]
    assert request["path"] == "/v1/chat/completions"
    assert request["headers"].get("Authorization") is None
    body = request["body"]
    assert body["model"] == "qwen2.5:14b"
    system, user = body["messages"]
    assert system["role"] == "system" and system["content"].startswith("be brief")
    # The schema is also stated in the prompt, for servers that ignore response_format.
    assert json.dumps(SCHEMA) in system["content"]
    assert user == {"role": "user", "content": "hello"}
    assert body["max_tokens"] == 4000 and "temperature" not in body
    assert body["response_format"] == {
        "type": "json_schema",
        "json_schema": {"name": "reply", "schema": SCHEMA, "strict": True},
    }


def test_openai_request_shape(server):
    server.queue(200, chat_reply(GOOD))
    llm = L.make_llm(
        "openai:some-model",
        {"OPENAI_API_KEY": "sk-secret", "OPENAI_BASE_URL": server.url + "/v1", L.ENV_MAX_TOKENS: "900"},
    )
    assert llm.complete("sys", "hi", SCHEMA) == GOOD
    request = server.requests[0]
    assert request["headers"]["Authorization"] == "Bearer sk-secret"
    # Not urllib's own agent, which some firewalls refuse.
    assert request["headers"]["User-Agent"] == L.USER_AGENT
    assert request["body"]["messages"][0]["role"] == "developer"
    assert request["body"]["max_completion_tokens"] == 900
    assert "max_tokens" not in request["body"]


def test_server_without_schema_support_falls_back_and_remembers(server):
    llm = compatible(server)
    # Refused in every try, not once: a relay may refuse a request now and then.
    for _ in range(3):
        server.queue(400, {"error": "response_format json_schema is not supported"})
    server.queue(200, chat_reply("```json\n" + GOOD + "\n```"))
    assert L.complete_json(llm, "sys", "hi", SCHEMA)["ok"] is True
    second = server.requests[3]["body"]
    assert second["response_format"] == {"type": "json_object"}
    assert json.dumps(SCHEMA) in second["messages"][0]["content"]
    assert llm.json_mode == L.JSON_OBJECT

    server.queue(200, chat_reply(GOOD))
    llm.complete("sys", "hi", SCHEMA)
    assert len(server.requests) == 5 and server.requests[4]["body"]["response_format"]["type"] == "json_object"


def test_json_mode_can_be_fixed_by_the_operator(server):
    llm = compatible(server, **{L.ENV_JSON_MODE: "prompt", L.ENV_TEMPERATURE: "0.7", L.ENV_API_KEY: "k"})
    server.queue(200, chat_reply("<think>let me see</think>" + GOOD))
    assert L.complete_json(llm, "sys", "hi", SCHEMA)["word"] == "ready"
    body = server.requests[0]["body"]
    assert "response_format" not in body and body["temperature"] == 0.7
    assert server.requests[0]["headers"]["Authorization"] == "Bearer k"


def test_plain_text_request_sends_no_response_format(server):
    server.queue(200, chat_reply("sure, sat works"))
    assert compatible(server).complete("sys", "hi") == "sure, sat works"
    assert "response_format" not in server.requests[0]["body"]


@pytest.mark.parametrize(
    "reply, expected",
    [
        (chat_reply(None, refusal="I can't help with that"), "declined"),
        (chat_reply("partial", finish="length"), "ran out of output tokens"),
        (chat_reply("x", finish="content_filter"), "content filter"),
        (chat_reply(""), "no text"),
        ({"choices": []}, "no choices"),
    ],
)
def test_unusable_replies_are_errors(server, reply, expected):
    server.queue(200, reply)
    with pytest.raises(L.LLMError, match=expected):
        compatible(server).complete("sys", "hi")


def test_schema_mismatch_is_an_error(server):
    server.queue(200, chat_reply(json.dumps({"ok": "yes", "word": "ready"})))
    with pytest.raises(L.LLMError, match="does not match the schema"):
        L.complete_json(compatible(server), "sys", "hi", SCHEMA)


def test_server_errors_are_retried_then_reported(server):
    waits = []
    settings = L.resolve_settings("local:m", {L.ENV_BASE_URL: server.url})
    llm = L.ChatCompletionsLLM(settings, sleep=waits.append)
    server.queue(503, {"error": "busy"})
    server.queue(429, {"error": "slow down"}, {"Retry-After": "7"})
    server.queue(200, chat_reply("ok then"))
    assert llm.complete("sys", "hi") == "ok then"
    assert waits == [1.0, 7.0]

    for _ in range(3):
        server.queue(500, {"error": "down"})
    with pytest.raises(L.LLMError) as failure:
        llm.complete("sys", "hi")
    assert failure.value.status == 500


def test_every_failure_is_tried_three_times_and_the_key_is_not_echoed(server):
    # A refused key as well: relays have answered 404 to a request they answered a moment later.
    for _ in range(3):
        server.queue(401, {"error": {"message": "invalid api key"}})
    llm = L.ChatCompletionsLLM(
        L.resolve_settings("local:m", {L.ENV_BASE_URL: server.url, L.ENV_API_KEY: "sk-secret"}),
        sleep=lambda s: None,
    )
    with pytest.raises(L.LLMError) as failure:
        llm.complete("sys", "hi")
    assert failure.value.status == 401 and "sk-secret" not in str(failure.value)
    assert len(server.requests) == 3 and str(failure.value).endswith("(3 tries)")
    # Tries that failed differently are each reported.
    server.queue(404, {"error": "model not exist"})
    server.queue(500, {"error": "upstream error"})
    server.queue(404, {"error": "model not exist"})
    with pytest.raises(L.LLMError) as failure:
        llm.complete("sys", "hi")
    assert failure.value.status == 404
    assert "try 1: model API returned status 404" in str(failure.value) and "try 2: model API returned status 500" in str(failure.value)


def test_unreachable_server_is_reported():
    probe = Server()
    url = probe.url
    probe.close()
    llm = L.ChatCompletionsLLM(
        L.resolve_settings("local:m", {L.ENV_BASE_URL: url, L.ENV_TIMEOUT: "2"}), sleep=lambda s: None
    )
    with pytest.raises(L.LLMError, match="could not reach"):
        llm.complete("sys", "hi")


# ---- Gemini ----------------------------------------------------------------


def gemini(server):
    settings = L.resolve_settings(
        "gemini:some-model", {"GEMINI_API_KEY": "g-secret", "GEMINI_BASE_URL": server.url + "/v1beta"}
    )
    return L.GeminiLLM(settings, sleep=lambda s: None)


def test_gemini_request_shape_and_reply(server):
    server.queue(
        200,
        {
            "status": "completed",
            "steps": [
                {"type": "thought", "content": [{"type": "text", "text": "ignored"}]},
                {"type": "model_output", "content": [{"type": "text", "text": GOOD}]},
            ],
        },
    )
    assert L.complete_json(gemini(server), "be brief", "hello", SCHEMA)["word"] == "ready"
    request = server.requests[0]
    assert request["path"] == "/v1beta/interactions"
    assert request["headers"]["x-goog-api-key"] == "g-secret"
    assert request["headers"]["Api-Revision"] == L.GEMINI_API_REVISION
    assert request["body"] == {
        "model": "some-model",
        "system_instruction": "be brief",
        "input": "hello",
        "generation_config": {"max_output_tokens": 4000},
        "store": False,
        "response_format": {"type": "text", "mime_type": "application/json", "schema": SCHEMA},
    }


@pytest.mark.parametrize(
    "reply, expected",
    [
        ({"status": "incomplete", "steps": []}, "ran out of output tokens"),
        ({"status": "failed"}, "status 'failed'"),
        ({"status": "completed", "steps": []}, "no text"),
    ],
)
def test_gemini_unusable_replies_are_errors(server, reply, expected):
    server.queue(200, reply)
    with pytest.raises(L.LLMError, match=expected):
        gemini(server).complete("sys", "hi")


# ---- command line ----------------------------------------------------------


def test_model_check_command(server, monkeypatch, capsys):
    monkeypatch.setenv(L.ENV_BASE_URL, server.url + "/v1")
    monkeypatch.setenv(L.ENV_MODEL, "openai-compatible:some-model")
    server.queue(200, chat_reply(GOOD))
    assert main(["model-check"]) == 0
    assert "openai-compatible:some-model: ok" in capsys.readouterr().out

    monkeypatch.setattr(L, "_RETRY_DELAYS_S", (0.0, 0.0))  # every failure is tried three times
    for _ in range(3):
        server.queue(401, {"error": "bad key"})
    assert main(["model-check"]) == 2
    assert "status 401" in capsys.readouterr().err


def test_commands_report_a_missing_model_setting(monkeypatch, capsys):
    for name in (L.ENV_MODEL, "OPENAI_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    assert main(["selftest", SAMPLE, "--model"]) == 2
    assert L.ENV_MODEL in capsys.readouterr().err
    assert main(["selftest", SAMPLE, "--model", "openai:some-model"]) == 2
    assert "OPENAI_API_KEY" in capsys.readouterr().err


# ---- Claude Code program ----------------------------------------------------


def fake_program(tmp_path, body):
    path = tmp_path / "claude"
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(0o755)
    return str(path)


def test_claude_code_program_is_called_without_tools_and_parsed(tmp_path):
    record = tmp_path / "seen.txt"
    program = fake_program(
        tmp_path,
        f"printf '%s\\n' \"$@\" > {record}\ncat >> {record}\n"
        "echo 'warning on stderr' >&2\n"
        """echo '{"is_error": false, "result": "x", "structured_output": {"ok": true, "word": "ready"}}'\n""",
    )
    llm = L.make_llm("claude-code:some-model", {L.ENV_CLAUDE_BIN: program})
    assert L.complete_json(llm, "be brief", "the user prompt", SCHEMA) == {"ok": True, "word": "ready"}
    seen = record.read_text()
    assert "--system-prompt\nbe brief\n" in seen and "--model\nsome-model\n" in seen
    assert "--json-schema\n" in seen and "--strict-mcp-config" in seen
    assert seen.rstrip().endswith("the user prompt")


def test_claude_code_program_errors_are_reported(tmp_path):
    failing = fake_program(tmp_path, """cat > /dev/null; echo '{"is_error": true, "result": "API Error: 400 too old"}'\n""")
    with pytest.raises(L.LLMError, match="too old"):
        L.make_llm("claude-code:m", {L.ENV_CLAUDE_BIN: failing}).complete("s", "u")
    silent = fake_program(tmp_path, "cat > /dev/null; echo 'not signed in' >&2; exit 1\n")
    with pytest.raises(L.LLMError, match="not signed in"):
        L.make_llm("claude-code:m", {L.ENV_CLAUDE_BIN: silent}).complete("s", "u")


# ---- failures that must not escape as other exceptions ----------------------


def test_bad_addresses_and_numbers_are_reported_as_settings_errors():
    with pytest.raises(L.LLMError, match="http://"):
        L.resolve_settings("local:m", {L.ENV_BASE_URL: "myserver/v1"})
    for variable, value in ((L.ENV_TIMEOUT, "0"), (L.ENV_MAX_TOKENS, "-5"), (L.ENV_TIMEOUT, "nan")):
        with pytest.raises(L.LLMError, match=variable):
            L.resolve_settings("local:m", {L.ENV_BASE_URL: "http://x/v1", variable: value})
    assert L.resolve_settings("local:m", {L.ENV_BASE_URL: "http://x/v1", L.ENV_TEMPERATURE: "0"}).temperature == 0


def test_reply_cut_short_is_a_model_error(server):
    for _ in range(3):
        server.queue(200, b'{"choices": [', {"Content-Length": "400"})
    with pytest.raises(L.LLMError):
        compatible(server).complete("sys", "hi")


def test_redirects_are_refused_so_the_key_stays_put(server):
    other = Server()
    try:
        for _ in range(3):
            server.queue(302, {}, {"Location": other.url + "/elsewhere"})
        llm = L.ChatCompletionsLLM(
            L.resolve_settings("local:m", {L.ENV_BASE_URL: server.url, L.ENV_API_KEY: "sk-secret"}),
            sleep=lambda s: None,
        )
        with pytest.raises(L.LLMError) as failure:
            llm.complete("sys", "hi")
        assert failure.value.status == 302 and other.requests == []
    finally:
        other.close()


def test_key_echoed_by_the_server_is_removed_from_the_error(server):
    for _ in range(3):
        server.queue(401, {"error": "invalid key sk-secret"})
    llm = L.ChatCompletionsLLM(
        L.resolve_settings("local:m", {L.ENV_BASE_URL: server.url, L.ENV_API_KEY: "sk-secret"}),
        sleep=lambda s: None,
    )
    with pytest.raises(L.LLMError) as failure:
        llm.complete("sys", "hi")
    assert "sk-secret" not in str(failure.value) and "[key]" in str(failure.value)


def test_server_that_fails_on_the_schema_gets_the_weaker_request(server):
    llm = compatible(server)
    for _ in range(3):
        server.queue(500, {"error": "grammar compilation failed"})
    server.queue(200, chat_reply(GOOD))
    assert L.complete_json(llm, "sys", "hi", SCHEMA)["ok"] is True
    assert server.requests[-1]["body"]["response_format"] == {"type": "json_object"}


# ---- second review -----------------------------------------------------------


def test_markers_and_cues_respect_what_they_are_made_of():
    from pale_user.schema import _contains_word as found, has_cue

    assert found("it was $40 each", "$40") and not found("it was $400", "$40") and not found("$40.50", "$40")
    assert found("about 90,000", "90,000") and not found("about 190,000", "90,000")
    assert found("8,500 a month", "8,500") and not found("18,500", "8,500")
    assert found("90k down", "90k") and not found("190k", "90k")
    assert has_cue("Any allergies?", ["allerg"]) and not has_cue("Shall I rebalance?", ["balance"])
    assert not has_cue("Does this framework suit you?", ["work"]) and has_cue("How is work going?", ["work"])


def test_fullest_object_in_the_reply_is_taken():
    reply = 'For example {"note": 1}. Here is mine: ' + GOOD + " Done."
    assert L.extract_json(reply) == {"ok": True, "word": "ready"}


def test_key_with_a_line_break_is_refused_unseen():
    with pytest.raises(L.LLMError) as failure:
        L.resolve_settings("openai:m", {"OPENAI_API_KEY": "sk-secret\nsk-second"})
    assert "OPENAI_API_KEY" in str(failure.value) and "sk-secret" not in str(failure.value)


def test_claude_program_that_cannot_be_run_is_a_model_error(tmp_path):
    not_executable = tmp_path / "claude"
    not_executable.write_text("echo hi\n")
    for target in (str(not_executable), str(tmp_path)):
        with pytest.raises(L.LLMError, match="cannot run"):
            L.make_llm("claude-code:m", {L.ENV_CLAUDE_BIN: target}).complete("s", "u")


def test_the_claude_code_program_reports_who_answered_and_is_given_the_effort(tmp_path):
    record = tmp_path / "seen.txt"
    program = fake_program(
        tmp_path,
        "if [ \"$1\" = --version ]; then echo '3.1.4 (Claude Code)'; exit 0; fi\n"
        f"printf '%s\\n' \"$@\" > {record}\ncat > /dev/null\n"
        """echo '{"type": "assistant", "message": {"model": "model-a", "content": []}}'\n"""
        """echo '{"type": "result", "is_error": false, "result": "x", "modelUsage": {"model-a": {}, "model-b": {}}}'\n""",
    )
    llm = L.make_llm("claude-code:m", {L.ENV_CLAUDE_BIN: program})
    # Nothing answered yet, so nothing is reported and the program is not asked its version.
    assert llm.served.to_dict() == {"models": [], "also_used": [], "program": None, "effort": "low"}
    assert llm.complete("s", "u") == "x"
    assert "--effort\nlow\n" in record.read_text() and "stream-json" in record.read_text()
    assert llm.served.to_dict() == {"models": ["model-a"], "also_used": ["model-b"],
                                    "program": "3.1.4 (Claude Code)", "effort": "low"}
    default = L.make_llm("claude-code:m", {L.ENV_CLAUDE_BIN: program}, effort=None)
    default.complete("s", "u")
    assert "--effort" not in record.read_text() and default.served.effort is None


def test_a_chat_completions_server_reports_its_model(monkeypatch):
    llm = L.make_llm("local:m", {L.ENV_BASE_URL: "http://localhost:1/v1"})
    monkeypatch.setattr(L, "post_json", lambda *a, **k: {"model": "m-2026-01", "choices": [
        {"message": {"content": "hi"}, "finish_reason": "stop"}]})
    assert llm.complete("s", "u") == "hi"
    assert llm.served.to_dict() == {"models": ["m-2026-01"], "also_used": [], "program": None, "effort": None}


def test_one_server_needs_one_pair_of_variables():
    # A relay or a server of one's own: the address and key every OpenAI client reads serve when the
    # simulator's own are not set, so that the agent's harness and the user's model share one pair.
    shared = {"OPENAI_BASE_URL": "https://relay.example/v1", "OPENAI_API_KEY": "sk-relay-key-123456"}
    settings = L.resolve_settings("openai-compatible:m", shared)
    assert (settings.base_url, settings.api_key) == ("https://relay.example/v1", "sk-relay-key-123456")
    # Its own address wins, and a key goes only to the address it was named with.
    own = {L.ENV_BASE_URL: "http://localhost:8000/v1", **shared}
    settings = L.resolve_settings("openai-compatible:m", own)
    assert settings.base_url == "http://localhost:8000/v1" and not settings.api_key
    settings = L.resolve_settings("openai-compatible:m", {**own, L.ENV_API_KEY: "sk-local-key-123456"})
    assert settings.api_key == "sk-local-key-123456"
    with pytest.raises(L.LLMError, match="PALE_USER_BASE_URL is not set, nor OPENAI_BASE_URL"):
        L.resolve_settings("openai-compatible:m", {"OPENAI_API_KEY": "sk-relay-key-123456"})
