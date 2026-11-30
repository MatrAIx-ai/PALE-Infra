"""A model for tests of harnesses that are whole programs: a local server that
speaks the OpenAI Chat Completions API and answers as a test tells it to.

A real harness (nanobot, Hermes Agent) is pointed at it in place of a model
provider, so that a run goes through the harness's own loop, its MCP client
and its memory, and comes out the same every time, with no key and no network.

    with ModelServer(decide) as server:
        server.url            # http://127.0.0.1:<port>/v1, the base URL to give the harness
        server.requests       # every chat completion asked for, in order

`decide(request)` is given a request's body and returns what the model says:
`say("text")`, or `call("tool", {...})` for one or more tool calls. A tool is
named as the App names it (`messages.send`) and found by the end of its name
with only letters and digits compared, since each harness names MCP tools its
own way (`mcp_pale_messages_send`, `mcp__pale__messages__send`). A harness
that shows the model a tool only through a bridge (Hermes's `tool_call`, with
the tools listed in the description of `tool_search`) is called through it. Helpers
read a request as a test needs it: `system`, `said` (the last user message),
`results` (the tool results since it), `tool_names`, `offers`.

Both the plain and the streamed form of an answer are served.
"""

from __future__ import annotations

import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Dict, List, Optional

MODEL = "scripted-model-1"


def say(text: str) -> Dict[str, Any]:
    return {"content": text}


def call(tool: str, arguments: Optional[Dict[str, Any]] = None, *more: tuple) -> Dict[str, Any]:
    """One tool call, or several: `call("a", {...}, ("b", {...}))`."""
    return {"calls": [(tool, arguments or {}), *more]}


def _text(content: Any) -> str:
    """A message's content as text, whether it is a string or a list of parts."""
    if isinstance(content, list):
        return "\n".join(part.get("text", "") for part in content if isinstance(part, dict))
    return content if isinstance(content, str) else ""


def system(request: Dict[str, Any]) -> str:
    return "\n".join(_text(m.get("content")) for m in request.get("messages", []) if m.get("role") in ("system", "developer"))


def said(request: Dict[str, Any]) -> str:
    """The last message of the user."""
    for message in reversed(request.get("messages", [])):
        if message.get("role") == "user":
            return _text(message.get("content"))
    return ""


def results(request: Dict[str, Any]) -> List[str]:
    """The tool results that came after the last message of the user."""
    out: List[str] = []
    for message in reversed(request.get("messages", [])):
        if message.get("role") == "user":
            break
        if message.get("role") == "tool":
            out.append(_text(message.get("content")))
    return out[::-1]


def tool_names(request: Dict[str, Any]) -> List[str]:
    return [tool.get("function", {}).get("name", "") for tool in request.get("tools") or []]


def _plain(name: str) -> str:
    return "".join(char for char in name.lower() if char.isalnum())


def _bridged(request: Dict[str, Any]) -> List[str]:
    """The tools a request offers only through a bridge: named in the description of `tool_search`."""
    if "tool_call" not in tool_names(request):
        return []
    listing = next((tool["function"].get("description", "") for tool in request.get("tools") or []
                    if tool.get("function", {}).get("name") == "tool_search"), "")
    return re.findall(r"^- (\S+):", listing, re.M)


def _found(names: List[str], tool: str) -> Optional[str]:
    found = [name for name in names if _plain(name).endswith(_plain(tool))]
    return min(found, key=len) if found else None


def offers(request: Dict[str, Any], tool: str) -> bool:
    return bool(_found(tool_names(request), tool) or _found(_bridged(request), tool))


def _function(request: Dict[str, Any], tool: str, arguments: Dict[str, Any]) -> Dict[str, str]:
    """The call as the model makes it: of the tool itself, or of the bridge to it."""
    direct = _found(tool_names(request), tool)
    if direct:
        return {"name": direct, "arguments": json.dumps(arguments)}
    behind = _found(_bridged(request), tool)
    if behind:
        return {"name": "tool_call", "arguments": json.dumps({"calls": [{"name": behind, "arguments": arguments}]})}
    raise KeyError(f"the request offers no tool ending in {tool!r}: {tool_names(request) + _bridged(request)}")


class ModelServer:
    def __init__(self, decide: Callable[[Dict[str, Any]], Dict[str, Any]]) -> None:
        self.decide = decide
        self.requests: List[Dict[str, Any]] = []  # the chat completions asked for, in order
        self.other: List[str] = []  # the paths of other requests, answered with 404
        self.errors: List[str] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args: Any) -> None:
                pass

            def _json(self, status: int, body: Dict[str, Any]) -> None:
                data = json.dumps(body).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self) -> None:  # noqa: N802
                self._json(200, {"object": "list", "data": [{"id": MODEL, "object": "model", "owned_by": "tests"}]})

            def do_POST(self) -> None:  # noqa: N802
                request = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0)) or 0) or b"{}")
                if not self.path.endswith("/chat/completions"):
                    # A harness asking the server what it is (Hermes asks an Ollama question): not the model's.
                    outer.other.append(self.path)
                    return self._json(404, {"error": {"message": f"no {self.path} here"}})
                outer.requests.append(request)
                try:
                    answer = outer.decide(request)
                    message: Dict[str, Any] = {"role": "assistant", "content": answer.get("content")}
                    if answer.get("calls"):
                        message["tool_calls"] = [
                            {"id": f"call_{len(outer.requests)}_{index}", "type": "function",
                             "function": _function(request, tool, arguments)}
                            for index, (tool, arguments) in enumerate(answer["calls"])]
                except Exception as exc:  # noqa: BLE001  a test's own mistake, to be shown by the test
                    outer.errors.append(f"{exc.__class__.__name__}: {exc}")
                    return self._json(500, {"error": {"message": str(exc)}})
                finish = "tool_calls" if message.get("tool_calls") else "stop"
                usage = {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110}
                base = {"id": f"chatcmpl-{len(outer.requests)}", "created": int(time.time()), "model": MODEL}
                if not request.get("stream"):
                    return self._json(200, {**base, "object": "chat.completion", "usage": usage,
                                            "choices": [{"index": 0, "message": message, "finish_reason": finish}]})
                delta: Dict[str, Any] = {"role": "assistant", "content": message["content"] or ""}
                if message.get("tool_calls"):
                    delta["tool_calls"] = [{"index": index, **one} for index, one in enumerate(message["tool_calls"])]
                chunks = [{**base, "object": "chat.completion.chunk",
                           "choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
                          {**base, "object": "chat.completion.chunk",
                           "choices": [{"index": 0, "delta": {}, "finish_reason": finish}]},
                          {**base, "object": "chat.completion.chunk", "choices": [], "usage": usage}]
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Connection", "close")
                self.end_headers()
                for chunk in chunks:
                    self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode("utf-8"))
                self.wfile.write(b"data: [DONE]\n\n")
                self.close_connection = True

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}/v1"

    def __enter__(self) -> "ModelServer":
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self._server.shutdown()
        self._server.server_close()
