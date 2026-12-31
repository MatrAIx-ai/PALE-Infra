"""A service for the tests of served Apps (test_served.py): one App of the public runtime, reached over HTTP.

It answers MCP's Streamable HTTP transport at /infra and /agent, and behind each
path is the runtime's own server for that App and role, spoken to over stdio.
So the App is Core's, with everything Core gives, and what is tested is the way
to it. The run and its state folder are the ones the runner names when it starts
a task's service (PALE_RUN_ID, PALE_STATE_DIR).

    python http_bridge.py --port 8931 --app mail --runtime CHECKOUT --registry FILE --node NODE [--stream] [--tokens]

--stream answers every request as an event stream, with a notification before
the reply. --tokens asks for `Authorization: Bearer` on each path: `infra-secret`
and `agent-secret`.
"""

import argparse
import json
import os
import subprocess
import sys
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

parser = argparse.ArgumentParser()
parser.add_argument("--port", type=int, required=True)
parser.add_argument("--app", required=True)
parser.add_argument("--runtime", required=True)
parser.add_argument("--registry", required=True)
parser.add_argument("--node", required=True)
parser.add_argument("--stream", action="store_true")
parser.add_argument("--tokens", action="store_true")
parser.add_argument("--fail", action="store_true", help="say why and end, before anything is served")
args = parser.parse_args()
if args.fail:
    print("the ledger's database is not there", flush=True)
    sys.exit(3)

children, sessions, lock = {}, {}, threading.Lock()


def child(role):
    if role not in children:
        children[role] = subprocess.Popen(
            [args.node, os.path.join(args.runtime, "runtime", "mcp-server.cjs"), "--app", args.app, "--role", role,
             "--run", os.environ["PALE_RUN_ID"], "--state-dir", os.environ["PALE_STATE_DIR"],
             "--registry", args.registry],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8", bufsize=1, cwd=args.runtime)
    return children[role]


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_):
        pass

    def _plain(self, status, text=""):
        body = text.encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _role(self):
        role = self.path.strip("/")
        if role not in ("infra", "agent"):
            self._plain(404, "no such path")
            return None
        if args.tokens and self.headers.get("Authorization") != f"Bearer {role}-secret":
            self._plain(401, "this path needs its token")
            return None
        return role

    def do_DELETE(self):
        role = self._role()
        if role:
            sessions.pop(self.headers.get("Mcp-Session-Id"), None)
            self._plain(200)

    def do_POST(self):
        role = self._role()
        if not role:
            return
        message = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        session = self.headers.get("Mcp-Session-Id")
        if message.get("method") == "initialize":
            session = uuid.uuid4().hex
            sessions[session] = role
        elif sessions.get(session) != role:
            return self._plain(400, "no session")
        with lock:
            process = child(role)
            process.stdin.write(json.dumps(message) + "\n")
            process.stdin.flush()
            if "id" not in message:
                return self._plain(202)
            reply = process.stdout.readline()
        if args.stream:
            aside = json.dumps({"jsonrpc": "2.0", "method": "notifications/message", "params": {"data": "working"}})
            body = f"event: message\ndata: {aside}\n\nevent: message\ndata: {reply.strip()}\n\n".encode()
            kind = "text/event-stream"
        else:
            body, kind = reply.encode(), "application/json"
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Mcp-Session-Id", session)
        self.end_headers()
        self.wfile.write(body)


ThreadingHTTPServer(("127.0.0.1", args.port), Handler).serve_forever()
