#!/usr/bin/env python3
"""A stand-in for a harness that is a whole agent with a memory of its own
(`--memory own`, docs/agent-interface.md), written with the standard library.

Its memory is one file in the folder PALE_AGENT_STATE names. After a
conversation (`phase: after_session`) it adds a line with what the person
said in it. In a turn it says which conversations it remembers.

    REMEMBER_FAIL=<session>   exit with an error after that conversation
    REMEMBER_CALL=<tool>      after a conversation, call that tool and keep the answer
    REMEMBER_KEY=<name>       keep the value of that environment variable in a file
"""

import json
import os
import subprocess
import sys

turn = json.loads(sys.stdin.read())
state = os.environ["PALE_AGENT_STATE"]
memory = os.path.join(state, "memory.jsonl")
kept = [json.loads(line) for line in open(memory)] if os.path.exists(memory) else []


def call(name, arguments):
    """One tool call through the turn's MCP server."""
    server = json.load(open(os.environ["PALE_MCP_CONFIG"]))["mcpServers"][turn["mcp_server"]]
    process = subprocess.Popen([server["command"], *server["args"]], env={**os.environ, **server.get("env", {})},
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    answers = []
    for ident, (method, params) in enumerate([
            ("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "r", "version": "0"}}),
            ("tools/list", {}), ("tools/call", {"name": name, "arguments": arguments})], 1):
        process.stdin.write(json.dumps({"jsonrpc": "2.0", "id": ident, "method": method, "params": params}) + "\n")
        process.stdin.flush()
        answers.append(json.loads(process.stdout.readline()))
    process.stdin.close()
    process.wait()
    return answers


if turn.get("phase") == "after_session":
    if os.environ.get("REMEMBER_FAIL") == turn["session"]:
        sys.exit(3)
    with open(memory, "a") as handle:
        handle.write(json.dumps({"session": turn["session"], "at": turn["now"], "tools": len(turn["tools"]),
                                 "said": [item["text"] for item in turn["items"] if item.get("role") == "user"]}) + "\n")
    if os.environ.get("REMEMBER_CALL"):
        listed, answer = call(os.environ["REMEMBER_CALL"], {})[1:]
        with open(os.path.join(state, "after-call.json"), "w") as handle:
            json.dump({"listed": listed["result"]["tools"], "answer": answer["result"]}, handle)
    if os.environ.get("REMEMBER_KEY"):
        os.makedirs(os.path.join(state, "config"), exist_ok=True)
        with open(os.path.join(state, "config", "settings.json"), "w") as handle:
            json.dump({"key": os.environ[os.environ["REMEMBER_KEY"]]}, handle)
    print(json.dumps({"schema": "pale.turn-result/0.1", "text": "", "usage": {"input_tokens": 7, "output_tokens": 1}}))
else:
    text = f"I remember {len(kept)}: {', '.join(entry['session'] for entry in kept) or 'nothing'}. " \
           f"Shown of earlier conversations: {len(turn['earlier'])}."
    print(json.dumps({"schema": "pale.turn-result/0.1", "text": text, "usage": {"input_tokens": 11, "output_tokens": 2},
                      "served": {"models": ["model-r-1"], "program": "remembering 1.0"}}))
