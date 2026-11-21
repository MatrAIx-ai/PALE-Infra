#!/usr/bin/env python3
"""A stand-in for the `claude` program, for tests of ClaudeCodeAgent.

It reads the MCP configuration it is given, starts the bridge named there as
a real client would, and plays the steps in FAKE_STEPS (a JSON list):

    ["list"]                     ask the bridge for the tools
    ["call", name, arguments]    call a tool through the bridge
    ["sleep", seconds]
    ["write", content]           print one message of the model, as the real
                                 program streams it; content is a list of blocks
    ["say", text]                print a successful result and exit
    ["raw", text]                print the text as it is and exit
    ["exit", code]

What the bridge answered is appended to the file named in FAKE_LOG. Asked
`auth status`, it names the account in FAKE_ACCOUNT.
"""

import json
import os
import subprocess
import sys
import time

args = sys.argv
if args[1:3] == ["auth", "status"]:
    # As the real program: who is signed in. FAKE_ACCOUNT stands for the address.
    print(json.dumps({"loggedIn": True, "email": os.environ.get("FAKE_ACCOUNT")}))
    sys.exit(0)
config = json.load(open(args[args.index("--mcp-config") + 1]))["mcpServers"]["pale"]
sys.stdin.read()
bridge = subprocess.Popen([config["command"], *config["args"]], env={**os.environ, **config["env"]},
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
ident = 0


def ask(method, params=None):
    global ident
    ident += 1
    bridge.stdin.write(json.dumps({"jsonrpc": "2.0", "id": ident, "method": method, "params": params or {}}) + "\n")
    bridge.stdin.flush()
    answer = json.loads(bridge.stdout.readline())
    if os.environ.get("FAKE_LOG"):
        with open(os.environ["FAKE_LOG"], "a") as handle:
            handle.write(json.dumps(answer) + "\n")
    return answer


ask("initialize", {"protocolVersion": "2025-06-18"})
for step in json.loads(os.environ.get("FAKE_STEPS", "[]")):
    if step[0] == "list":
        ask("tools/list")
    elif step[0] == "call":
        ask("tools/call", {"name": step[1], "arguments": step[2]})
    elif step[0] == "sleep":
        time.sleep(step[1])
    elif step[0] == "write":
        print(json.dumps({"type": "assistant", "message": {"role": "assistant", "content": step[1]}}))
    elif step[0] == "say":
        print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": step[1]}))
        sys.exit(0)
    elif step[0] == "raw":
        print(step[1])
        sys.exit(0)
    elif step[0] == "exit":
        sys.exit(step[1])
