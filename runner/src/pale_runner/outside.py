"""A run that another program drives: its sessions begin when that program
says so, and its agent's turns can be taken there.

Some agents cannot be started by the runner once per turn: a framework
starts them itself, in its own way, on its own side of a container (Harbor's
agents are such, harbor-agent/). For them the runner is the engine and the
other program the driver:

    pale-run run TASK --agent outside:<label> --control DIR --out RUN &
    pale-run control DIR open              # the next session may begin
    pale-run control DIR next              # what is there to do now?
    pale-run control DIR next --answer F   # the turn's result; what now?

`--control DIR` makes the run wait at the start of every session until the
driver has asked `open`: with any agent, so that a driver can hold each
session inside a step of its own. With `--agent outside:<label>` the agent's
turns are handed out as well: `next` answers with the turn (what to tell the
agent, and the MCP server through which it reaches the task's tools), the
driver has its agent take it, and gives back the result, a
`pale.turn-result/0.1` object as every harness writes one (harness.py), or
`{"error": "..."}` when its agent failed.

Each reply is one JSON object with a `state`:

    session      a session has begun (`session`; `sessions`: the authored ones of the run)
    turn         a turn waits to be taken (see `OutsideAgent`)
    session_end  no session is going on (`session`: the one that ended; `then`: what comes
                 next: "session" (an authored one), "wakeup" (one the agent set itself), "end")
    done         the run is over and its record is written (`status`, `faults`)
    gone         there is no run at DIR

Everything else is the run's as ever: the simulated user answers the text
that ends a turn, every tool call goes through the runner, the record is the
same. DIR is the runner's alone (0700); whoever can write there drives the run.
"""

from __future__ import annotations

import json
import os
import socket
import socketserver
import threading
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

from pale_user.llm import LLMError

from pale_runner import relay
from pale_runner.agent import Call
from pale_runner.harness import RESULT_SCHEMA, CommandAgent, said

OUTSIDE = "outside:"  # `--agent outside:<label>`
SOCKET, DONE, TURN = "control", "done.json", "turn.json"  # in the control folder
TOOLS = "pale-tools"  # the folder of the tools' socket, beside the turns' folders
SETTLE = 5.0  # seconds a reply under way has to be written once the run is over
THEN_SESSION, THEN_WAKEUP, THEN_END = "session", "wakeup", "end"


class _Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True


class Desk:
    """Where a run and its driver meet: the run's thread comes here before
    and after each session and with each turn of an outside agent; the driver
    asks over the socket `control` in `folder`."""

    def __init__(self, folder: Any) -> None:
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        os.chmod(self.folder, 0o700)
        for name in (SOCKET, DONE, TURN):
            (self.folder / name).unlink(missing_ok=True)
        self.sessions: List[str] = []  # the authored sessions of the run, told with each that begins
        self._state = threading.Condition()
        self._opened = 0  # sessions the driver has let begin
        self._begun = 0  # sessions that have begun
        self._names: List[str] = []  # each of them
        self._session: Optional[str] = None  # the one going on
        self._last: Dict[str, Any] = {"session": None, "then": THEN_SESSION}  # the one that ended last
        self._turns = 0
        self._turn: Optional[Dict[str, Any]] = None  # handed out, not answered
        self._answer: Optional[Dict[str, Any]] = None
        self._abandoned = False  # the run gave up a turn whose result the driver has not brought yet
        self._done: Optional[Dict[str, Any]] = None
        self._replying = 0
        desk = self

        class Handler(socketserver.StreamRequestHandler):
            def handle(self) -> None:
                with desk._state:
                    desk._replying += 1
                try:
                    try:
                        request = json.loads(self.rfile.readline().decode("utf-8"))
                    except ValueError:
                        request = {}
                    reply = desk._reply(request if isinstance(request, dict) else {})
                    try:
                        self.wfile.write((json.dumps(reply, ensure_ascii=False) + "\n").encode("utf-8"))
                    except (BrokenPipeError, ConnectionResetError):
                        pass  # the driver did not wait
                finally:
                    with desk._state:
                        desk._replying -= 1
                        desk._state.notify_all()

        self._server = _Server(str(self.folder / SOCKET), Handler)
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    # -- the run's side ----------------------------------------------------------

    def before(self, session: str) -> None:
        """Wait until the driver lets the next session begin."""
        with self._state:
            self._state.wait_for(lambda: self._opened > self._begun)
            self._begun += 1
            self._names.append(session)
            self._session = session
            self._state.notify_all()

    def after(self, session: str, then: str) -> None:
        """A session is over; `then` is what comes next (THEN_*)."""
        with self._state:
            self._session, self._last = None, {"session": session, "then": then}
            self._state.notify_all()

    def wake(self) -> None:
        with self._state:
            self._state.notify_all()

    def hand_out(self, turn: Dict[str, Any], timeout: float,
                 failed: Callable[[], Optional[BaseException]]) -> Dict[str, Any]:
        """Give the driver a turn and wait for its result. Returns early, with
        `{}`, when `failed` says the runner ended the turn itself. Raises
        LLMError when no result came in time. A turn the run gave up either
        way is still the driver's to bring back: no other is handed out before."""
        with self._state:
            self._state.wait_for(lambda: not self._abandoned)
            self._turns += 1
            self._turn, self._answer = {**turn, "turn": self._turns}, None
            _write(self.folder / TURN, self._turn)
            self._state.notify_all()
            came = self._state.wait_for(lambda: self._answer is not None or failed() is not None, timeout)
            answer, self._answer = self._answer, None
            if answer is None:
                self._abandoned, self._turn = True, None
                if came:
                    return {}
                raise LLMError("the turn was not taken in time outside the runner")
            return answer

    def finish(self, result: Dict[str, Any]) -> None:
        """The run is over, however it ended; every driver that waits is told."""
        with self._state:
            self._done = {"status": result.get("status"), "faults": list(result.get("faults") or []),
                          **({"problem": result["problem"]} if result.get("problem") else {})}
            _write(self.folder / DONE, {"state": "done", **self._done})
            self._session = None
            self._state.notify_all()

    def close(self) -> None:
        """Stop answering, once the replies under way are written."""
        with self._state:
            self._state.wait_for(lambda: self._replying == 0, SETTLE)
        self._server.shutdown()
        self._server.server_close()
        (self.folder / SOCKET).unlink(missing_ok=True)

    # -- the driver's side ------------------------------------------------------

    def _reply(self, request: Dict[str, Any]) -> Dict[str, Any]:
        operation = request.get("op")
        with self._state:
            if operation == "open":
                # The session that begins on this question, or the one going on (asked twice, one
                # session all the same). Told also when it is over already: `next` then says so.
                mark = self._begun if self._session is None else self._begun - 1
                if self._done is None and self._session is None:
                    self._opened = mark + 1
                    self._state.notify_all()
                    self._state.wait_for(lambda: self._begun > mark or self._done is not None)
                if self._begun > mark:
                    return {"state": "session", "session": self._names[mark], "sessions": list(self.sessions)}
            elif operation == "next":
                if "answer" in request:
                    answer = request["answer"] if isinstance(request["answer"], dict) else {"error": "no JSON object"}
                    if self._turn is not None:
                        self._answer, self._turn = answer, None
                    elif not self._abandoned:
                        return {"state": "error", "error": "no turn waits for a result"}
                    self._abandoned = False  # brought back; had the run given it up, it goes on now
                    self._state.notify_all()
                self._state.wait_for(lambda: self._turn is not None or self._session is None
                                     or self._done is not None)
                if self._done is None and self._turn is not None:
                    return {"state": "turn", **self._turn, "request_file": str(self.folder / TURN)}
            else:
                return {"state": "error", "error": "op is open or next"}
            if self._done is not None:
                return {"state": "done", **self._done}
            return {"state": "session_end", **self._last}


def _write(path: Path, value: Dict[str, Any]) -> None:
    """Whole or not at all: a reader never finds half a file."""
    part = path.with_name(path.name + ".part")
    part.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    os.replace(part, path)


def ask(folder: Any, request: Dict[str, Any], timeout: Optional[float] = None) -> Dict[str, Any]:
    """One question of a driver to the run at `folder`, and its reply. A run
    that is over and has stopped answering is still `done`, from the file it
    left; a folder with no run is `gone`."""
    folder = Path(folder)
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as link:
            link.settimeout(timeout)
            link.connect(str(folder / SOCKET))
            link.sendall((json.dumps(request, ensure_ascii=False) + "\n").encode("utf-8"))
            data = b""
            while not data.endswith(b"\n"):
                chunk = link.recv(65536)
                if not chunk:
                    break
                data += chunk
        if data:
            return json.loads(data.decode("utf-8"))
    except socket.timeout:
        return {"state": "error", "error": "the run did not answer in time"}
    except (OSError, ValueError):
        pass
    try:  # the run ended between the question and its reply, or before
        return json.loads((folder / DONE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"state": "gone"}


def tools_socket() -> str:
    """Where an outside agent's bridge finds the tools: one path for the
    whole run, known before the run starts, since a driver may have to name it
    when it sets its agent up. Beside the turns' folders (PALE_TURN_DIR)."""
    return str(Path(relay.turn_folder_parent() or ".") / TOOLS / "s")


class OutsideAgent(CommandAgent):
    """An agent started by the driver, not by the runner. A turn is handed
    out as:

        session, turn    the session's id, and the turn's number in the run
        memory           the agent's memory by name (`--memory`)
        first            the agent has put nothing in this conversation yet
        fresh            what to tell an agent that starts empty each turn: what the runner's
                         own agents are told, and the conversation so far as its memory gives it
        continued        what to tell an agent that keeps the conversation itself: the time and
                         what is new; on its first turn of a conversation also what every
                         agent is told about a turn and its tools
        mcp              the MCP server that serves the task's tools (`name`, `command`, `args`)

    Which text to use is the driver's to know: an agent that it can let go on
    where it stopped is told `continued` (with `--memory own`: remembering is
    then the agent's own to do, between conversations too); any other is
    told `fresh` and started anew. The conversations from before the task,
    which every memory is given, come with the first turn of the run, in both
    texts: there is no start of this agent between conversations.

    The tools are served on one socket for the whole run, to the turn that is
    being taken and to nothing else; when a turn is over, every process of the
    agent's user is ended, as after a harness's turn (relay.stop_user)."""

    def __init__(self, label: str, desk: Desk, timeout: float = 3600.0, result_chars: int = 6000,
                 guard: Optional[Callable[[Any], bool]] = None) -> None:
        if not label.strip():
            raise ValueError("outside: needs a name for the agent, as outside:<label>")
        self.name = OUTSIDE + label.strip()
        self.desk = desk
        self.guard = guard or (lambda value: False)
        self.timeout, self.result_chars = timeout, result_chars
        self._state = None  # no folder of the runner's: what the agent keeps is with its driver
        self._before: List[str] = []  # conversations from before the task, not yet told
        self._door: Optional[relay.Door] = None
        self._tools: Optional[_Server] = None
        self.socket_path = tools_socket()

    def _serve(self) -> None:
        """The tools' socket, made once: in a folder that stays the runner's,
        the socket itself the agent's user's (PALE_TURN_OWNER)."""
        folder = Path(self.socket_path).parent
        folder.mkdir(parents=True, exist_ok=True)
        Path(self.socket_path).unlink(missing_ok=True)
        agent = self

        class Handler(socketserver.StreamRequestHandler):
            def handle(self) -> None:
                relay.answer_on(self, agent._door)

        self._tools = _Server(self.socket_path, Handler)
        owner = relay.turn_owner()
        if owner is not None:
            relay._hand_over(folder, owner, [Path(self.socket_path)])
        threading.Thread(target=self._tools.serve_forever, daemon=True).start()

    def _ask(self, request: Dict[str, Any], tools: Sequence[Dict[str, Any]], call: Call) -> Dict[str, Any]:
        if self._tools is None:
            self._serve()
        new, prompt = request["new"], request["prompt"]
        before = "".join(text + "\n\n" for text in self._before)
        turn = {
            "session": request["session"], "memory": request["memory"], "first": new["first"],
            "fresh": f"{prompt['system']}\n\n{before}{prompt['input']}",
            "continued": (f"{prompt['system']}\n\n{before}{new['text']}" if new["first"] else new["text"]),
            "mcp": {"name": relay.SERVER, **relay.bridge_server(self.socket_path)},
        }
        door = relay.Door(tools, call, self._refused, stop=self.desk.wake)
        self._door = door
        try:
            answer = self.desk.hand_out(turn, self.timeout, lambda: door.failure)
        finally:
            door.close()
            self._door = None
            owner = relay.turn_owner()
            if owner is not None:
                relay.stop_user(owner)
        if door.failure is not None:
            raise door.failure
        if isinstance(answer.get("error"), str) or not isinstance(answer.get("text"), str):
            error = str(answer.get("error") or "the result has no 'text'").strip().replace("\n", " ")
            raise LLMError("the agent's turn failed outside the runner: "
                           + (relay.WITHHELD if self._refused(error) else error[-300:]))
        self._before = []  # told
        return {**answer, "schema": RESULT_SCHEMA}

    def after_session(self, session: Dict[str, Any]) -> Dict[str, Any]:
        """A conversation has ended. This agent is not started for it: one of
        the task it was in itself, and one from before the task (which reaches
        a memory before the first session) is kept to be told at its first turn."""
        if self._tools is None:
            owner = session.get("owner") or "the user"
            self._before.append("\n".join([f"[A conversation with {owner} on {session.get('at')}]",
                                           *said(session.get("items", []), owner)]))
        return {"usage": None, "state": []}

    def finish(self, out_dir: Any) -> Optional[Dict[str, Any]]:
        if self._tools is not None:
            self._tools.shutdown()
            self._tools.server_close()
            Path(self.socket_path).unlink(missing_ok=True)
            self._tools = None
        return None
