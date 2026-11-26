#!/usr/bin/env python3
"""A stand-in harness for tests of `--agent exec:`, and the smallest client of
the exchange in docs/agent-interface.md, written with the standard library.

It reads the turn on its standard input, starts the MCP server named in the
file PALE_MCP_CONFIG points to, and plays the steps in FAKE_STEPS (a JSON list):

    ["list"]                     list the tools
    ["call", name, arguments]    call a tool, by the name the server gives it
    ["say", text, extra]         write the turn result with this text (extra: more fields) and exit
    ["raw", text]                write the text as it is and exit
    ["exit", code]
    ["sleep", seconds]

The turn it read is written to FAKE_TURN, and each answer of the server is
appended to FAKE_LOG.
"""

import json
import os
import subprocess
import sys
import time

turn = json.loads(sys.stdin.read())
if os.environ.get("FAKE_TURN"):
    with open(os.environ["FAKE_TURN"], "w") as handle:
        json.dump(turn, handle)

server = json.load(open(os.environ["PALE_MCP_CONFIG"]))["mcpServers"][turn["mcp_server"]]
if os.environ.get("FAKE_SERVER"):  # the configuration as the harness found it
    with open(os.environ["FAKE_SERVER"], "w") as handle:
        json.dump({"config": os.environ["PALE_MCP_CONFIG"], "server": server,
                   "folder_mode": os.stat(os.path.dirname(os.environ["PALE_MCP_CONFIG"])).st_mode & 0o777,
                   "cwd_owner": os.stat(os.getcwd()).st_uid}, handle)
process = subprocess.Popen([server["command"], *server["args"]], env={**os.environ, **server.get("env", {})},
                           stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
ident = 0


def ask(method, params=None):
    """One JSON-RPC request to the server, one answer."""
    global ident
    ident += 1
    process.stdin.write(json.dumps({"jsonrpc": "2.0", "id": ident, "method": method, "params": params or {}}) + "\n")
    process.stdin.flush()
    answer = json.loads(process.stdout.readline())
    if os.environ.get("FAKE_LOG"):
        with open(os.environ["FAKE_LOG"], "a") as handle:
            handle.write(json.dumps(answer) + "\n")
    return answer


ask("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "fake", "version": "0"}})
for step in json.loads(os.environ.get("FAKE_STEPS", "[]")):
    if step[0] == "list":
        ask("tools/list")
    elif step[0] == "call":
        ask("tools/call", {"name": step[1], "arguments": step[2]})
    elif step[0] == "sleep":
        time.sleep(step[1])
    elif step[0] == "say":
        print("some text a harness may write before its result")
        print(json.dumps({"schema": "pale.turn-result/0.1", "text": step[1], **(step[2] if len(step) > 2 else {})}))
        sys.exit(0)
    elif step[0] == "raw":
        print(step[1])
        sys.exit(0)
    elif step[0] == "exit":
        sys.exit(step[1])
