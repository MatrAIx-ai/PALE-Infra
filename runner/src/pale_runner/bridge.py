"""A small MCP server that hands every request to the runner.

Some agent programs can only reach tools through MCP servers they start
themselves. This is such a server. It holds no tools of its own: for
`tools/list` and `tools/call` it asks the runner over a local socket, so every
call of the agent still goes through the runner, which records it and passes
it to the App's Agent connection.

    python -m pale_runner.bridge SOCKET_PATH

Tool names. MCP clients commonly allow only letters, digits, `_` and `-` in a
tool's name, and the Apps' tools have dots (`mail.draft.create`). The runner
gives each tool a name without dots and maps it back; this file passes names
through unchanged.
"""

from __future__ import annotations

import json
import socket
import sys
from typing import Any, Dict

PROTOCOL = "2025-06-18"


def ask(path: str, request: Dict[str, Any]) -> Dict[str, Any]:
    """One request to the runner, one reply."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as link:
        link.connect(path)
        link.sendall((json.dumps(request) + "\n").encode("utf-8"))
        data = b""
        while not data.endswith(b"\n"):
            chunk = link.recv(65536)
            if not chunk:
                break
            data += chunk
    return json.loads(data.decode("utf-8"))


def handle(path: str, message: Dict[str, Any]) -> Any:
    method = message.get("method")
    if method == "initialize":
        asked = (message.get("params") or {}).get("protocolVersion") or PROTOCOL
        return {"protocolVersion": asked, "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "pale", "version": "0.1.0"}}
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": ask(path, {"op": "list"})["tools"]}
    if method == "tools/call":
        params = message.get("params") or {}
        result = ask(path, {"op": "call", "name": params.get("name"), "arguments": params.get("arguments") or {}})["result"]
        return {"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}],
                "isError": result.get("status") not in ("ok", "committed")}
    raise LookupError(method)


def main() -> int:
    path = sys.argv[1]
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except ValueError:
            continue
        if "id" not in message:
            continue  # a notification
        try:
            reply = {"jsonrpc": "2.0", "id": message["id"], "result": handle(path, message)}
        except LookupError:
            reply = {"jsonrpc": "2.0", "id": message["id"], "error": {"code": -32601, "message": "Method not available"}}
        except Exception as exc:  # noqa: BLE001
            reply = {"jsonrpc": "2.0", "id": message["id"],
                     "error": {"code": -32603, "message": f"The runner did not answer ({exc.__class__.__name__})."}}
        sys.stdout.write(json.dumps(reply, ensure_ascii=False) + "\n")
        sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
