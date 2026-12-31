"""A client for one MCP server, reached over stdio or over HTTP.

The public runtime starts one server process per App and per role. Each line
on its stdin is one JSON-RPC request and each line on its stdout one reply.
`McpProcess` starts such a process, performs the MCP handshake and makes calls.

`McpHttp` makes the same calls of a server that is reached at an address: an
App that is a service on this machine or beside it (served.py). It speaks MCP's
Streamable HTTP transport: every request is a POST of one JSON-RPC message,
answered with that message's reply as JSON or as the events of a stream.

Neither knows anything about Apps: `world.py` does.
"""

from __future__ import annotations

import json
import queue
import subprocess
import threading
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Sequence

PROTOCOL = "2025-11-25"
STDERR_KEPT = 4000  # characters of the server's error output kept for messages


class McpError(Exception):
    """The server could not be reached, did not answer, or refused the request.

    A tool that ran and reported a failure of its own (for example
    `permission_denied`) is not an McpError: that is a result.
    """


class McpProcess:
    def __init__(
        self,
        argv: Sequence[str],
        name: str,
        client_name: str = "pale-runner",
        timeout: float = 30.0,
        cwd: Optional[str] = None,
    ) -> None:
        self.name = name
        self.client_name = client_name
        self.timeout = timeout
        self._next = 0
        self._replies: "queue.Queue[Optional[Dict[str, Any]]]" = queue.Queue()
        self._stderr: List[str] = []
        self._lock = threading.Lock()
        try:
            self._child = subprocess.Popen(
                list(argv), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", bufsize=1, cwd=cwd,
            )
        except OSError as exc:
            raise McpError(f"{name}: cannot start {argv[0]!r} ({exc})") from exc
        threading.Thread(target=self._read_stdout, daemon=True).start()
        threading.Thread(target=self._read_stderr, daemon=True).start()

    # -- reading -----------------------------------------------------------

    def _read_stdout(self) -> None:
        assert self._child.stdout is not None
        for line in self._child.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                message = json.loads(line)
            except ValueError:
                message = None
            if isinstance(message, dict):
                self._replies.put(message)
            else:
                self._stderr.append(f"(not a JSON-RPC message on stdout) {line[:200]}")
        self._replies.put(None)  # the server is gone

    def _read_stderr(self) -> None:
        assert self._child.stderr is not None
        for line in self._child.stderr:
            self._stderr.append(line.rstrip())
            if sum(len(x) for x in self._stderr) > STDERR_KEPT:
                del self._stderr[0]

    def errors(self) -> str:
        return "\n".join(self._stderr)[-STDERR_KEPT:]

    # -- requests ----------------------------------------------------------

    def _write(self, message: Dict[str, Any]) -> None:
        assert self._child.stdin is not None
        try:
            self._child.stdin.write(json.dumps(message, ensure_ascii=False) + "\n")
            self._child.stdin.flush()
        except (OSError, ValueError) as exc:
            raise McpError(f"{self.name}: the server is not running. {self.errors()}") from exc

    def request(self, method: str, params: Optional[Dict[str, Any]] = None) -> Any:
        """Send one request and return its `result`. One request at a time."""
        with self._lock:
            self._next += 1
            ident = self._next
            self._write({"jsonrpc": "2.0", "id": ident, "method": method, "params": params or {}})
            while True:
                try:
                    reply = self._replies.get(timeout=self.timeout)
                except queue.Empty:
                    raise McpError(f"{self.name}: no reply to {method} within {self.timeout:g} s") from None
                if reply is None:
                    raise McpError(f"{self.name}: the server exited during {method}. {self.errors()}")
                if reply.get("id") is None and "error" in reply:
                    raise McpError(f"{self.name}: {reply['error'].get('message')}")
                if reply.get("id") != ident:
                    continue  # a late reply to a request that timed out
                if "error" in reply:
                    error = reply["error"]
                    raise McpError(f"{self.name}: {method} failed: {error.get('message')} (code {error.get('code')})")
                return reply.get("result")

    def initialize(self) -> Dict[str, Any]:
        result = self.request("initialize", {
            "protocolVersion": PROTOCOL, "capabilities": {},
            "clientInfo": {"name": self.client_name, "version": "0.1.0"},
        })
        self._write({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})
        return result

    def list_tools(self) -> List[Dict[str, Any]]:
        result = self.request("tools/list")
        if not isinstance(result, dict) or not isinstance(result.get("tools"), list):
            raise McpError(f"{self.name}: tools/list returned no list of tools")
        return list(result["tools"])

    def call(self, tool: str, arguments: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Call a tool and return its structured result, whatever its status."""
        result = self.request("tools/call", {"name": tool, "arguments": arguments or {}})
        content = result.get("structuredContent") if isinstance(result, dict) else None
        if not isinstance(content, dict):
            raise McpError(f"{self.name}: {tool} returned no structured result")
        return content

    def close(self) -> None:
        try:
            if self._child.stdin is not None:
                self._child.stdin.close()
            self._child.wait(timeout=3)
        except (OSError, subprocess.TimeoutExpired):
            self._child.kill()
            self._child.wait(timeout=3)
        for pipe in (self._child.stdout, self._child.stderr):
            if pipe is not None:
                try:
                    pipe.close()
                except OSError:
                    pass


class McpHttp:
    """One MCP server at an address (MCP's Streamable HTTP transport). The same
    calls as `McpProcess`, one request at a time."""

    def __init__(self, url: str, name: str, client_name: str = "pale-runner", timeout: float = 30.0,
                 token: Optional[str] = None) -> None:
        self.url = url
        self.name = name
        self.client_name = client_name
        self.timeout = timeout
        self.info: Dict[str, Any] = {}  # what the server said of itself when greeted (`serverInfo`)
        self._token = token
        self._session: Optional[str] = None
        self._protocol: Optional[str] = None
        self._next = 0
        self._lock = threading.Lock()
        # No proxy: the address is this machine's or one beside it, and a proxy of the environment would
        # send the task's requests, and the token, elsewhere.
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def errors(self) -> str:
        return ""

    def _headers(self) -> Dict[str, str]:
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        if self._token:
            headers["Authorization"] = "Bearer " + self._token
        if self._session:
            headers["Mcp-Session-Id"] = self._session
        if self._protocol:
            headers["MCP-Protocol-Version"] = self._protocol
        return headers

    def _post(self, message: Dict[str, Any], what: str) -> Optional[Dict[str, Any]]:
        """Send one message. Returns the reply that has the message's id, or
        None for a message that has none (a notification)."""
        body = json.dumps(message, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(self.url, data=body, headers=self._headers(), method="POST")
        try:
            with self._opener.open(request, timeout=self.timeout) as answer:
                session = answer.headers.get("Mcp-Session-Id")
                if session:
                    self._session = session
                if "id" not in message:
                    return None
                kind = (answer.headers.get("Content-Type") or "").split(";")[0].strip().lower()
                if kind == "text/event-stream":
                    return self._from_stream(answer, message["id"], what)
                try:
                    reply = json.loads(answer.read().decode("utf-8"))
                except ValueError:
                    raise McpError(f"{self.name}: the answer to {what} is not JSON") from None
        except urllib.error.HTTPError as exc:
            said = exc.read(300).decode("utf-8", "replace").strip()
            error = McpError(f"{self.name}: {what} was answered with HTTP {exc.code} at {self.url}"
                             + (f": {said}" if said else ""))
            error.refused = exc.code in (401, 403)  # the server is there and will not have this caller
            raise error from None
        except (urllib.error.URLError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            raise McpError(f"{self.name}: no answer to {what} from {self.url} ({reason})") from None
        if isinstance(reply, list):  # a batch with the one reply
            reply = next((one for one in reply if isinstance(one, dict) and one.get("id") == message["id"]), None)
        if not isinstance(reply, dict):
            raise McpError(f"{self.name}: the answer to {what} is not a JSON-RPC reply")
        return reply

    def _from_stream(self, answer: Any, ident: int, what: str) -> Dict[str, Any]:
        """The reply with this id among a stream's events. A server may send
        notifications and requests of its own before it; they are passed over."""
        data: List[str] = []
        for raw in answer:
            line = raw.decode("utf-8", "replace").rstrip("\r\n")
            if line.startswith("data:"):
                data.append(line[5:].lstrip(" "))
                continue
            if line or not data:
                continue
            try:
                message = json.loads("\n".join(data))
            except ValueError:
                message = None
            data = []
            if isinstance(message, dict) and message.get("id") == ident and ("result" in message or "error" in message):
                return message
        raise McpError(f"{self.name}: the stream that answered {what} ended without its reply")

    def request(self, method: str, params: Optional[Dict[str, Any]] = None) -> Any:
        with self._lock:
            self._next += 1
            reply = self._post({"jsonrpc": "2.0", "id": self._next, "method": method, "params": params or {}}, method)
            assert reply is not None
            if "error" in reply:
                error = reply["error"] if isinstance(reply["error"], dict) else {}
                raise McpError(f"{self.name}: {method} failed: {error.get('message')} (code {error.get('code')})")
            return reply.get("result")

    def initialize(self) -> Dict[str, Any]:
        result = self.request("initialize", {
            "protocolVersion": PROTOCOL, "capabilities": {},
            "clientInfo": {"name": self.client_name, "version": "0.1.0"},
        })
        if isinstance(result, dict):
            self._protocol = result.get("protocolVersion") if isinstance(result.get("protocolVersion"), str) else None
            self.info = result.get("serverInfo") if isinstance(result.get("serverInfo"), dict) else {}
        with self._lock:
            self._post({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}}, "notifications/initialized")
        return result

    list_tools = McpProcess.list_tools
    call = McpProcess.call

    def close(self) -> None:
        """Ends the session, where the server gave one."""
        if not self._session:
            return
        request = urllib.request.Request(self.url, headers=self._headers(), method="DELETE")
        try:
            self._opener.open(request, timeout=3).close()
        except (urllib.error.URLError, OSError):
            pass  # a server need not let a session be ended
        self._session = None
