"""A client for one MCP server reached over stdio.

The public runtime starts one server process per App and per role. Each line
on its stdin is one JSON-RPC request and each line on its stdout one reply.
This client starts such a process, performs the MCP handshake and makes calls.
It knows nothing about Apps: `world.py` does.
"""

from __future__ import annotations

import json
import queue
import subprocess
import threading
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
