"""The task's tools, served to a program in another process for one turn.

An agent that runs as its own program (the Claude Code program, or any
harness named with `--agent exec:...`) reaches the task's tools through an
MCP server it starts itself: `bridge.py`, named in an MCP configuration file
written for the turn. The bridge holds no tools. It asks the runner over a
local socket, so every call still goes through the runner's call function,
which records it and passes it to the App.

For the length of one turn `run_with_tools` writes that configuration,
answers the bridge, runs the program, and closes:

- one call is served at a time, and none is served, or still running, once
  the turn is over;
- when the runner ends the turn or fails while serving a call, the program is
  stopped at once and what was raised is raised again here;
- the program runs in an empty directory of its own, and finds the
  configuration's path in the environment variable PALE_MCP_CONFIG;
- the program runs in a process group of its own: when it runs out of time
  or the runner stops it, every process it started (a wrapper's children,
  its MCP server) is stopped with it.

A program in a container of its own (the harness kept apart from the task's
files) needs two things the host's defaults do not give it: a bridge command
that exists in its container, and the turn's folder at the same path there.
`PALE_BRIDGE_COMMAND` replaces the command written into the configuration
(`python3 /pale/bridge.py`: bridge.py is the standard library only), and
`PALE_TURN_DIR` is where each turn's folder is made, to be mounted into the
container (docs/agent-interface.md, "In a container of its own").

A program run as another user of the same machine (the harness kept apart
from the task's files by a process boundary, as in a Harbor environment)
needs the turn's folder to be its own. `PALE_TURN_OWNER=UID:GID` gives that
user the configuration, the socket and the empty working directory; the
folder itself stays the runner's, and can be entered but not listed. When
the turn is over, every process of that user is ended (`stop_user`).

Tool names. MCP clients commonly allow only letters, digits, `_` and `-`, and
the Apps' tools have dots (`mail.draft.create`). Each tool is served under a
name without dots and mapped back.
"""

from __future__ import annotations

import json
import os
import shlex
import signal
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence

from pale_user.llm import LLMError

SERVER = "pale"  # the MCP server's name in the configuration; a client names the tools mcp__pale__<tool>
CONFIG_ENV = "PALE_MCP_CONFIG"  # the program finds the configuration's path here
BRIDGE_ENV = "PALE_BRIDGE_COMMAND"  # the command that starts the bridge, written into the configuration
TURN_DIR_ENV = "PALE_TURN_DIR"  # where each turn's folder is made; default /tmp
OWNER_ENV = "PALE_TURN_OWNER"  # UID:GID of the user the program runs as, given its turn's files
STATE_ENV = "PALE_AGENT_STATE"  # a folder that is the program's own for the whole run
TURN_OVER = {"status": "turn_over", "message": "This turn has ended."}
SETTLE = 10.0  # seconds to collect the output of a program that was stopped
STOP_GRACE = 2.0  # seconds a program that is stopped has to end by itself
WITHHELD = "(withheld: it holds what no record may keep)"


class Withheld(LLMError):
    """A turn stopped because something in it may be in no record (the
    address of the account that runs a Claude Code program). The turn is a
    fault and is not started again: a retry would leave out of the record that
    it happened."""


def detail(outcome: "Outcome", guard: Callable[[Any], bool], last: bool = True) -> str:
    """What the program wrote, for an error message: 300 characters of its
    error output (or of its output), withheld when the guard objects."""
    text = (outcome.err or outcome.out).strip().replace("\n", " ")
    if guard(text):  # all of it: the 300 characters could begin in the middle of what is guarded
        return WITHHELD
    return text[-300:] if last else text[:300]


def _stop(process: "subprocess.Popen[str]") -> None:
    """Stop the program and every process of its group: asked to end first,
    which a `docker run` client passes on to its container (run it with
    `--init`), then made to. The program is not reaped in between, so its
    group cannot have been taken by another process."""
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(process.pid, sig)
        except OSError:  # the group has ended already
            pass
        if sig == signal.SIGTERM:
            time.sleep(STOP_GRACE)
    try:
        process.kill()
    except OSError:
        pass


def _collect(process: "subprocess.Popen[str]") -> tuple:
    """The output of a stopped program. A process that left its group can
    still hold the pipes open; it is not waited for."""
    try:
        return process.communicate(timeout=SETTLE)
    except subprocess.TimeoutExpired:
        for pipe in (process.stdout, process.stderr):
            if pipe is not None:
                pipe.close()
        process.wait()
        return "", ""


def bridge_server(socket_path: str) -> Dict[str, Any]:
    """The configuration's entry for the bridge: this Python and this checkout,
    or the command PALE_BRIDGE_COMMAND gives, for a program whose own
    environment has neither."""
    given = os.environ.get(BRIDGE_ENV, "").strip()
    if given:
        words = shlex.split(given)
        return {"command": words[0], "args": [*words[1:], socket_path]}
    return {"command": sys.executable, "args": ["-m", "pale_runner.bridge", socket_path],
            "env": {"PYTHONPATH": str(Path(__file__).resolve().parent.parent)}}


def turn_folder_parent() -> Optional[str]:
    """Where a turn's folder is made. A Unix socket's path is limited to about
    a hundred characters, so the default is /tmp, where paths are short. A
    folder that is not there is a failure of the runner's setup, not of the
    agent (RunnerFailure)."""
    given = os.environ.get(TURN_DIR_ENV, "").strip()
    if given:
        if not os.path.isdir(given):
            from pale_runner.agent import RunnerFailure  # agent.py imports this module
            raise RunnerFailure(NotADirectoryError(f"{TURN_DIR_ENV} names {given}, which is not a folder"))
        return given
    return "/tmp" if os.path.isdir("/tmp") else None


def turn_owner() -> Optional[tuple]:
    """The (uid, gid) PALE_TURN_OWNER names, or None. A value that is not
    UID:GID is a failure of the runner's setup (RunnerFailure)."""
    given = os.environ.get(OWNER_ENV, "").strip()
    if not given:
        return None
    try:
        uid, gid = (int(part) for part in given.split(":"))
    except ValueError:
        from pale_runner.agent import RunnerFailure  # agent.py imports this module
        raise RunnerFailure(ValueError(f"{OWNER_ENV} is {given!r}; it is UID:GID")) from None
    return uid, gid


def state_folder() -> Path:
    """A new folder for what the program keeps from one turn to the next,
    beside the turns' folders, and its user's own when PALE_TURN_OWNER names
    one. It is `state` in a folder that stays the runner's: the user of a
    folder in /tmp could move it away and put a link to another in its place,
    which the runner would then read as that user's files. It lasts as long
    as the run; whoever asked for it removes the folder around it."""
    around = Path(tempfile.mkdtemp(prefix="pale-agent-state-", dir=turn_folder_parent()))
    folder = around / "state"
    folder.mkdir()
    owner = turn_owner()
    if owner is not None:
        try:
            os.chmod(around, 0o711)  # passed through, not listed and not written to
            os.chown(folder, *owner)
        except OSError as exc:
            from pale_runner.agent import RunnerFailure
            raise RunnerFailure(exc) from exc
    return folder


def _hand_over(folder: Path, owner: tuple, paths: Sequence[Path]) -> None:
    """Give `owner` the turn's files. The folder stays the runner's: it can be
    entered, not listed or changed, by the program's user."""
    try:
        os.chmod(folder, 0o711)
        for path in paths:
            os.chown(path, *owner)
    except OSError as exc:
        from pale_runner.agent import RunnerFailure
        raise RunnerFailure(exc) from exc


def stop_user(owner: tuple) -> None:
    """Every process of the program's user, ended. A process the program left
    behind (one that left its group and its output) would otherwise outlive
    the turn, and the run. Done as that user, with kill(-1), which reaches its
    processes only; and only by a runner that is root, for a user not its own."""
    if os.geteuid() != 0 or owner[0] in (0, os.geteuid()):
        return
    subprocess.run([sys.executable, "-c", "import os, signal\ntry: os.kill(-1, signal.SIGKILL)\nexcept OSError: pass"],
                   user=owner[0], group=owner[1], extra_groups=[], capture_output=True, timeout=30, check=False)


def mcp_name(tool: str) -> str:
    """A tool's name in a form MCP clients accept (no dots)."""
    return tool.replace(".", "__")


def served_tools(tools: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The tools as the bridge lists them: name without dots, description, input schema."""
    return [{"name": mcp_name(tool["name"]), "description": tool.get("description", ""),
             "inputSchema": tool.get("inputSchema") or {"type": "object", "properties": {}}} for tool in tools]


@dataclass
class Outcome:
    """How the program ended."""

    out: str
    err: str
    returncode: Optional[int]
    timed_out: bool
    asked_for_tools: bool  # the program's MCP client listed the tools


class Door:
    """The tools of one turn, as a bridge asks for them over a socket: the
    list, and one call at a time. Calls arrive on the server's threads while
    another thread waits for the turn to end; `close` is taken by that thread,
    so that no call is still running, or can start, once it returns.

    `guard` looks at a call's arguments before the call reaches an App; text
    it returns stops the turn as a fault (`Withheld`). When the runner ends
    the turn or fails while serving a call, what was raised is kept in
    `failure`, `stop` is called (to stop whoever is taking the turn), and
    every later call is answered with TURN_OVER. Raises LLMError when two
    tools would share a name once their dots are replaced."""

    def __init__(self, tools: Sequence[Dict[str, Any]], call: Callable[[str, Dict[str, Any]], Dict[str, Any]],
                 guard: Optional[Callable[[Any], Optional[str]]] = None,
                 stop: Optional[Callable[[], Any]] = None) -> None:
        self.names: Dict[str, str] = {}
        for tool in tools:
            if self.names.setdefault(mcp_name(tool["name"]), tool["name"]) != tool["name"]:
                raise LLMError(f"two tools have the name '{mcp_name(tool['name'])}' once their dots are replaced")
        self.listed = served_tools(tools)
        self.call, self.guard, self.stop = call, guard, stop
        self.gate = threading.Lock()
        self.closed = False
        self.failure: Optional[BaseException] = None
        self.asked_for_tools = False

    def answer(self, request: Dict[str, Any]) -> Dict[str, Any]:
        if request.get("op") == "list":
            self.asked_for_tools = True
            return {"tools": self.listed}
        with self.gate:
            if self.closed or self.failure is not None:
                return {"result": TURN_OVER}
            try:
                refused = self.guard(request.get("arguments")) if self.guard else None
                if refused:
                    raise Withheld(refused)  # before the call reaches an App
                # A name that is not one of the tools is passed on as the program gave it.
                tool = self.names.get(request.get("name"), str(request.get("name")))
                return {"result": self.call(tool, request.get("arguments"))}
            except BaseException as exc:  # noqa: BLE001
                # The runner ended the turn or failed: whoever takes the turn is stopped at once.
                self.failure = exc
                if self.stop is not None:
                    self.stop()
                return {"result": TURN_OVER}

    def close(self) -> None:
        with self.gate:  # waits for a call that is still running
            self.closed = True


def answer_on(handler: socketserver.StreamRequestHandler, door: Optional[Door]) -> None:
    """Read one request of a bridge from `handler` and write the door's reply;
    with no door (no turn is being taken), no tools and no call."""
    try:
        request = json.loads(handler.rfile.readline().decode("utf-8"))
    except ValueError:
        return
    if door is not None:
        reply = door.answer(request)
    else:
        reply = {"tools": []} if request.get("op") == "list" else {"result": TURN_OVER}
    try:
        handler.wfile.write((json.dumps(reply, ensure_ascii=False) + "\n").encode("utf-8"))
    except (BrokenPipeError, ConnectionResetError):
        pass  # whoever asked was stopped before the answer reached it


class _Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True


def run_with_tools(
    build: Callable[[Path], List[str]],
    stdin: str,
    tools: Sequence[Dict[str, Any]],
    call: Callable[[str, Dict[str, Any]], Dict[str, Any]],
    timeout: float,
    guard: Optional[Callable[[Any], Optional[str]]] = None,
    env: Optional[Mapping[str, str]] = None,
    name: str = "the agent's program",
) -> Outcome:
    """Run the program `build(config)` returns, with the tools served through
    the MCP configuration file `config`, and `stdin` as its input.

    `guard` looks at a call's arguments before the call reaches an App; text
    it returns stops the turn as a fault (`Withheld`). `env` is added to the
    program's environment. Raises LLMError when the program cannot be started
    or two tools would share a name; raises again whatever the runner raised
    while serving a call."""
    state: Dict[str, Any] = {"process": None}
    door = Door(tools, call, guard, stop=lambda: state["process"] is not None and _stop(state["process"]))

    class Handler(socketserver.StreamRequestHandler):
        def handle(self) -> None:
            answer_on(self, door)

    timed_out = False
    owner = turn_owner()
    with tempfile.TemporaryDirectory(prefix="pale-agent-", dir=turn_folder_parent()) as folder:
        socket_path = str(Path(folder) / "s")
        config = Path(folder) / "mcp.json"
        config.write_text(json.dumps({"mcpServers": {SERVER: bridge_server(socket_path)}}), encoding="utf-8")
        empty = Path(folder) / "cwd"
        empty.mkdir()
        command = build(config)
        with _Server(socket_path, Handler) as server:
            if owner is not None:
                _hand_over(Path(folder), owner, [config, empty, Path(socket_path)])
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                # Output that is not UTF-8 is read with replacement characters, not as a crash.
                process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                           stderr=subprocess.PIPE, encoding="utf-8", errors="replace",
                                           cwd=str(empty), start_new_session=True,
                                           env={**os.environ, **(env or {}), CONFIG_ENV: str(config)})
            except OSError as exc:
                server.shutdown()
                raise LLMError(f"cannot run {name}: {exc.__class__.__name__}") from exc
            state["process"] = process
            try:
                out, err = process.communicate(stdin, timeout=timeout)
            except subprocess.TimeoutExpired:
                # The program, or a process of its group holding its output open, is still there,
                # unreaped, so its group cannot have been taken by another process.
                timed_out = True
                _stop(process)
                out, err = _collect(process)
            finally:
                server.shutdown()
                door.close()  # waits for a call that is still running
                if owner is not None:
                    stop_user(owner)
    if door.failure is not None:
        raise door.failure
    return Outcome(out=out, err=err, returncode=process.returncode, timed_out=timed_out,
                   asked_for_tools=door.asked_for_tools)
