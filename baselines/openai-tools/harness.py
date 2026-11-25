#!/usr/bin/env python3
"""A baseline agent harness: a model of the OpenAI Chat Completions API that
calls the task's tools with the API's own tool calling, run by the runner once
per turn through `--agent exec:` (docs/agent-interface.md).

    pale-run run <task> --agent "exec:python3 baselines/openai-tools/harness.py --model gpt-5-mini"

What it does in a turn: it reads the turn on its standard input, gives the
model the runner's reference prompt and the task's tools as functions, and
loops: each tool call the model asks for goes to the MCP server the runner
names in PALE_MCP_CONFIG, and its result goes back to the model, until the
model answers without a tool call. That answer is the text that ends the turn.

The runner's own agent for such models is the JSON loop (`--loop json`), which
shows the tools as text and asks for one JSON step at a time. Here the model
calls tools as its API lets it, with the same prompt and no instructions of
this harness's own. A few settings differ as well (output limit, how much of a
tool's result is shown, reasoning effort); baselines/README.md lists them.

The key is read from OPENAI_API_KEY and the address from OPENAI_BASE_URL
(default https://api.openai.com/v1), so another server that speaks the same
API serves too. It needs the standard library only.
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import platform
import subprocess
import sys
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional

VERSION = "0.1"
RESULT_SCHEMA = "pale.turn-result/0.1"
DEFAULT_URL = "https://api.openai.com/v1"
EFFORTS = ("minimal", "low", "medium", "high")
MAX_REQUESTS = 100  # model requests in one turn; the runner also limits tool calls (--max-steps)
TRIES = 3  # tries in all of a request that failed, whatever the failure
# Seconds for one request. The runner stops a turn after 900 s in all, so one
# request with its tries must stay well inside that.
TIMEOUT = 120.0


class Mcp:
    """The runner's MCP server for this turn, spoken to over its standard input and output."""

    def __init__(self, config_path: str, server: str) -> None:
        with open(config_path, encoding="utf-8") as handle:
            entry = json.load(handle)["mcpServers"][server]
        self.process = subprocess.Popen([entry["command"], *entry.get("args", [])],
                                        env={**os.environ, **entry.get("env", {})}, stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, text=True, encoding="utf-8")
        self.ident = 0
        self.ask("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                "clientInfo": {"name": "openai-tools-harness", "version": VERSION}})
        self.send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def send(self, message: Dict[str, Any]) -> None:
        assert self.process.stdin is not None
        self.process.stdin.write(json.dumps(message, ensure_ascii=False) + "\n")
        self.process.stdin.flush()

    def ask(self, method: str, params: Dict[str, Any]) -> Dict[str, Any]:
        self.ident += 1
        self.send({"jsonrpc": "2.0", "id": self.ident, "method": method, "params": params})
        assert self.process.stdout is not None
        line = self.process.stdout.readline()
        if not line:
            raise RuntimeError(f"the MCP server closed during '{method}'")
        answer = json.loads(line)
        if "error" in answer:
            raise RuntimeError(f"the MCP server refused '{method}': {answer['error'].get('message')}")
        return answer["result"]

    def call(self, name: str, arguments: Dict[str, Any]) -> str:
        """A tool's result as the text the server gives (the App's result as JSON)."""
        result = self.ask("tools/call", {"name": name, "arguments": arguments})
        return "".join(part.get("text", "") for part in result.get("content", []) if part.get("type") == "text")

    def close(self) -> None:
        try:
            if self.process.stdin:
                self.process.stdin.close()
            self.process.wait(timeout=10)
        except Exception:  # noqa: BLE001
            self.process.kill()


def functions(tools: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The turn's tools in the API's form, under the names the MCP server serves them by."""
    out = []
    for tool in tools:
        schema = tool.get("inputSchema") or {}
        if schema.get("type") != "object":
            schema = {"type": "object", "properties": {}, **{k: v for k, v in schema.items() if k != "type"}}
        out.append({"type": "function", "function": {
            "name": tool["name"], "description": tool.get("description") or "", "parameters": schema}})
    return out


def post(url: str, key: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """One request to the API. Any failure is tried again, TRIES tries in all:
    relays refuse a request now and then (even with 404) and answer the same one
    a moment later. After the last try the error says what each try got. The key
    is removed from anything quoted, since the runner keeps the harness's error
    output in the record."""
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    failures: List[str] = []
    for attempt in range(1, TRIES + 1):
        # A User-Agent of its own: some firewalls refuse urllib's "Python-urllib/3.x".
        request = urllib.request.Request(url, data=data, method="POST", headers={
            "Content-Type": "application/json", "Authorization": f"Bearer {key}",
            "User-Agent": "pale-infra"})
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            failures.append(f"{exc.code} {_said(exc.read())}".replace(key, "[key]")[:80])
        except (urllib.error.URLError, http.client.HTTPException, TimeoutError, ConnectionError, ValueError) as exc:
            # ValueError: an answer that is not JSON, or was cut off.
            failures.append(f"no usable answer ({exc.__class__.__name__}: {exc})".replace(key, "[key]")[:80])
        if attempt < TRIES:
            time.sleep(2 ** attempt)
    # Short enough to be kept whole: the runner keeps the last 300 characters of the error.
    if len(set(failures)) == 1:
        raise RuntimeError(f"the API failed {TRIES} tries, each with {failures[0]}")
    raise RuntimeError(f"the API failed {TRIES} tries: " + "; ".join(failures))


def _said(raw: bytes) -> str:
    """What an error answer says: the API's `error.message` when it has one, else its text."""
    text = raw.decode("utf-8", "replace")
    try:
        error = json.loads(text).get("error")
    except (ValueError, AttributeError):
        return text.strip()
    if isinstance(error, dict) and isinstance(error.get("message"), str):
        return error["message"]
    return error if isinstance(error, str) else text.strip()


def _arguments(raw: Any) -> Dict[str, Any]:
    """The model's arguments; what is not a JSON object is passed on as it was, for the App to refuse.
    None or blank is no arguments, as the runner reads it for its own agents."""
    if raw is None or isinstance(raw, str) and not raw.strip():
        return {}
    try:
        value = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        value = None
    return value if isinstance(value, dict) else {"_unreadable_arguments": raw}


def _count(usage: Dict[str, float], reported: Any) -> None:
    """Add one response's usage. input_tokens leaves out the cached part, which is counted apart,
    as the runner's other agents count them."""
    if not isinstance(reported, dict):
        return
    prompt = reported.get("prompt_tokens") or 0
    cached = (reported.get("prompt_tokens_details") or {}).get("cached_tokens") or 0
    usage["input_tokens"] = usage.get("input_tokens", 0) + prompt - cached
    usage["cache_read_input_tokens"] = usage.get("cache_read_input_tokens", 0) + cached
    usage["output_tokens"] = usage.get("output_tokens", 0) + (reported.get("completion_tokens") or 0)


def take_turn(turn: Dict[str, Any], mcp: Mcp, model: str, effort: Optional[str], max_tokens: Optional[int],
              url: str, key: str) -> Dict[str, Any]:
    messages: List[Dict[str, Any]] = [{"role": "system", "content": turn["prompt"]["system"]},
                                      {"role": "user", "content": turn["prompt"]["input"]}]
    tools = functions(turn.get("tools") or [])
    usage: Dict[str, float] = {"model_requests": 0}
    models: List[str] = []
    for _ in range(MAX_REQUESTS):
        body: Dict[str, Any] = {"model": model, "messages": messages}
        if tools:
            body["tools"] = tools
        if effort:
            body["reasoning_effort"] = effort
        if max_tokens:
            body["max_completion_tokens"] = max_tokens
        reply = post(url.rstrip("/") + "/chat/completions", key, body)
        usage["model_requests"] += 1
        _count(usage, reply.get("usage"))
        if isinstance(reply.get("model"), str) and reply["model"] not in models:
            models.append(reply["model"])
        choices = reply.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise RuntimeError("the API returned no choices")
        choice = choices[0]
        said = choice.get("message") if isinstance(choice.get("message"), dict) else {}
        # As the runner's own request code reads a reply (pale_user.llm): none of
        # these is the model's answer, and a cut tool call is not run.
        if said.get("refusal"):
            raise RuntimeError("the model declined the request")
        if choice.get("finish_reason") == "length":
            raise RuntimeError("the model's answer was cut short (finish_reason 'length')")
        if choice.get("finish_reason") == "content_filter":
            raise RuntimeError("the answer was blocked by a content filter")
        calls = said.get("tool_calls") or []
        content = said.get("content") if isinstance(said.get("content"), str) else ""
        if not calls and not content.strip():
            raise RuntimeError("the model returned neither text nor a tool call")
        kept: Dict[str, Any] = {"role": "assistant", "content": said.get("content")}
        if calls:
            kept["tool_calls"] = calls
        messages.append(kept)
        if not calls:
            return {"schema": RESULT_SCHEMA, "text": content, "usage": usage,
                    "served": {"models": models, "also_used": [],
                               "program": f"openai-tools-harness {VERSION}; python {platform.python_version()}",
                               "effort": effort},
                    "messages": messages[2:]}
        for each in calls:
            function = each.get("function") or {}
            text = mcp.call(function.get("name", ""), _arguments(function.get("arguments")))
            messages.append({"role": "tool", "tool_call_id": each.get("id"), "content": text})
    raise RuntimeError(f"the model kept calling tools past {MAX_REQUESTS} requests in one turn")


def main() -> int:
    parser = argparse.ArgumentParser(description="An OpenAI tool-calling harness for pale-run (exec:).")
    parser.add_argument("--model", required=True, help="the model as the API names it, e.g. gpt-5-mini")
    parser.add_argument("--effort", choices=EFFORTS, help="reasoning_effort; default: the model's own")
    parser.add_argument("--max-tokens", type=int, help="max_completion_tokens; default: the API's own")
    args = parser.parse_args()
    key = os.environ.get("OPENAI_API_KEY", "").strip()
    if not key:
        print("OPENAI_API_KEY is not set", file=sys.stderr)
        return 1
    url = os.environ.get("OPENAI_BASE_URL", "").strip() or DEFAULT_URL
    turn = json.loads(sys.stdin.buffer.read().decode("utf-8"))  # the runner writes UTF-8, whatever the locale
    mcp: Optional[Mcp] = None
    try:
        mcp = Mcp(os.environ["PALE_MCP_CONFIG"], turn["mcp_server"])
        result = take_turn(turn, mcp, args.model, args.effort, args.max_tokens, url, key)
    except Exception as exc:  # noqa: BLE001
        # Any failure is the harness's: the runner records it as a fault, not as the agent's answer.
        print(f"{exc.__class__.__name__}: {exc}".replace(key, "[key]"), file=sys.stderr)
        return 1
    finally:
        if mcp is not None:
            mcp.close()
    sys.stdout.buffer.write((json.dumps(result, ensure_ascii=False) + "\n").encode("utf-8"))
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
