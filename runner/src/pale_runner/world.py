"""The Apps of one run, as the runner sees them.

For every App the runner holds two connections to the public runtime's Core:

- the Infra connection, used to load the task's data, apply scripted events,
  move the App's clock, take snapshots and reset;
- the Agent connection, which lists and runs only the business tools the
  task's policy allows. Calls of the agent under test go through this one, so
  Core enforces what the agent may do. The runner never gives the agent the
  Infra connection.

A task with messages from other Apps adds one connection per publisher to the
runtime's Messaging module, which checks the publisher's grant, finds the
receiving App and has it commit the message. The agent is not given these
either.

Time. Each App has its own clock. Core moves it in two ways: an applied event
moves it to the event's time, and `env.advance_time` (runtime 1.6.0 and later)
moves it without touching business data. `World.advance_all` is the barrier
described in the runtime's `docs/runtime-time.md`: every App is brought to the
same instant and each clock is read back before anyone acts again.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import signal
import subprocess
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

from pale_runner.mcp import McpError, McpHttp, McpProcess
from pale_runner.served import Served, launch

try:  # Python 3.11+
    import tomllib
except ModuleNotFoundError:  # pragma: no cover
    import tomli as tomllib

ADVANCE = "env.advance_time"
PUBLISH = "router.publish"
ROUTER = "runtime/messaging/service.cjs"
REGISTRIES = ("examples/registry.json", "apps.registry.json")
OK_STATUSES = ("ok", "committed", "ready")
TRANSPORT_ERROR = "transport_error"  # the App did not answer; not a result of the App


# The statuses with which Core itself turns an event away: the event is not well formed, its id was
# used for other content, the version or the clock is not where the runner holds it. These are a
# defect of the task or of the run, never the App saying that what the event is about is not there,
# and no event is skipped for one of them. Any other status that is not `committed` is the App's own
# refusal (`invalid_event`, or a code of the App's own such as Calendar's `stale_event`).
NOT_THE_APPS_REFUSAL = frozenset({
    "invalid_arguments", "invalid_configuration", "invalid_seed", "invalid_plugin_result", "invalid_state",
    "invalid_time", "idempotency_conflict", "permission_denied", "stale_version", "unknown_tool"})


class WorldError(Exception):
    """An App could not be started, loaded or brought to the required time."""


class BarrierError(WorldError):
    """The Apps are not all at the required time. The run must not continue."""


def instant(text: str) -> datetime:
    """A timestamp with an explicit offset, as an instant."""
    if not isinstance(text, str):
        raise ValueError(f"not a timestamp: {text!r}")
    value = datetime.fromisoformat(text.strip().replace("Z", "+00:00").replace("z", "+00:00"))
    if value.tzinfo is None:
        raise ValueError(f"timestamp without a UTC offset: {text!r}")
    return value


def find_node() -> str:
    for candidate in (os.environ.get("PALE_NODE"), shutil.which("node"),
                      "/opt/homebrew/opt/node@22/bin/node", "/opt/homebrew/bin/node", "/usr/local/bin/node"):
        if candidate and Path(candidate).exists():
            return candidate
    raise WorldError("Node.js was not found. Install Node 18 or later, or set PALE_NODE to the node binary.")


def find_registry(runtime_root: Any, apps: Sequence[str]) -> Path:
    """The first registry of the checkout that lists every App the task needs."""
    root = Path(runtime_root)
    seen = []
    for name in REGISTRIES:
        path = root / name
        if not path.exists():
            continue
        try:
            listed = {item["app_id"] for item in json.loads(path.read_text(encoding="utf-8"))["apps"]}
        except (ValueError, KeyError, TypeError) as exc:
            raise WorldError(f"{path}: not a registry ({exc.__class__.__name__})") from exc
        if set(apps) <= listed:
            return path
        seen.append(f"{name} has {sorted(listed)}")
    raise WorldError(
        f"no registry under {root} lists all of {sorted(apps)}: " + ("; ".join(seen) or "no registry file found")
    )


LOCK = Path(__file__).resolve().parents[2] / "runtime.lock.json"  # the runtime this runner is tested against
DEFAULT_RUNTIME = LOCK.parent.parent / ".upstream" / "runtime"  # where setup.sh puts it


def pinned_commit() -> Optional[str]:
    try:
        return json.loads(LOCK.read_text(encoding="utf-8")).get("commit")
    except (OSError, ValueError):
        return None


def default_runtime() -> Optional[str]:
    """PALE_RUNTIME, or the checkout setup.sh made."""
    given = os.environ.get("PALE_RUNTIME")
    if given:
        return given
    return str(DEFAULT_RUNTIME) if (DEFAULT_RUNTIME / "runtime" / "mcp-server.cjs").exists() else None


def runtime_revision(runtime_root: Any) -> Dict[str, Any]:
    """What was run, for the record: the checkout's commit, the runtime's
    version, and whether the commit is the one this runner is tested against
    (`pinned`; None when either commit is unknown)."""
    root = Path(runtime_root)
    # Inside this repository the path is written from its root, so that a
    # record does not carry the folders of the machine it was made on.
    try:
        shown = str(root.resolve().relative_to(LOCK.parent.parent))
    except ValueError:
        shown = str(root)
    out: Dict[str, Any] = {"path": shown}
    try:
        done = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True, timeout=10)
        if done.returncode == 0:
            out["commit"] = done.stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        pass
    try:
        out["runtime_version"] = json.loads((root / "runtime" / "package.json").read_text(encoding="utf-8")).get("version")
    except (OSError, ValueError):
        pass
    wanted = pinned_commit()
    out["pinned"] = (out["commit"] == wanted) if wanted and out.get("commit") else None
    return out


# Parts of a task directory that neither a run nor its grade reads.
NOT_DIGESTED = ("README.md", "solution")


def task_named(task_root: Any) -> Optional[str]:
    """The task's own name, as its task.toml gives it ([task] name:
    "pale-dev/flight"), or None. The folder's name does not say: in Harbor
    every task is at /task."""
    try:
        name = (tomllib.loads((Path(task_root) / "task.toml").read_text(encoding="utf-8")).get("task") or {}).get("name")
    except (OSError, ValueError):
        return None
    return " ".join(name.split())[:120] or None if isinstance(name, str) else None


def task_digest(task_root: Any) -> str:
    """A SHA-256 of everything in a task that a run or its grade reads: the
    whole directory except its README and `solution/`, and except hidden
    files and `__pycache__`. Two runs with the same digest ran the same task;
    a change to the persona, the timeline, the data, the hint or the rubric
    changes it. Paths and contents both count."""
    root = Path(task_root)
    digest = hashlib.sha256()
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        parts = path.relative_to(root).parts
        if parts[0] in NOT_DIGESTED or any(part.startswith(".") or part == "__pycache__" for part in parts):
            continue
        digest.update("/".join(parts).encode("utf-8") + b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def infra_revision() -> Dict[str, Any]:
    """What made the run: the version of this infrastructure, the commit of
    this repository, and whether the code of the runner or the simulated user
    differed from that commit (`modified`). The last two are None outside a
    git checkout."""
    from pale_runner import __version__
    root = LOCK.parent.parent
    out: Dict[str, Any] = {"version": __version__, "commit": None, "modified": None}
    try:
        done = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True, timeout=10)
        if done.returncode == 0:
            out["commit"] = done.stdout.strip()
            status = subprocess.run(["git", "-C", str(root), "status", "--porcelain", "--", "runner/src", "user-sim/src"],
                                    capture_output=True, text=True, timeout=10)
            out["modified"] = bool(status.stdout.strip()) if status.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired):
        pass
    return out


def shell_named() -> Optional[str]:
    """What the runner was started inside, as whoever started it says in
    PALE_SHELL: "Harbor 0.27.0" when PALE's layer for Harbor started it
    (harbor-agent/). None for a run on its own. It is written to the record
    and changes nothing about the run."""
    return " ".join((os.environ.get("PALE_SHELL") or "").split())[:80] or None


class World:
    def __init__(
        self,
        runtime_root: Any,
        run_id: str,
        state_dir: Any,
        registry: Optional[Any] = None,
        node: Optional[str] = None,
        log: Optional[Callable[[Dict[str, Any]], None]] = None,
        timeout: float = 30.0,
    ) -> None:
        self.runtime_root = Path(runtime_root).resolve()
        self.server = self.runtime_root / "runtime" / "mcp-server.cjs"
        if not self.server.exists():
            raise WorldError(f"{self.runtime_root} is not a checkout of the public runtime (no runtime/mcp-server.cjs)")
        self.run_id = run_id
        self.state_dir = Path(state_dir).resolve()
        self.registry = Path(registry).resolve() if registry else None
        self.node = node or find_node()
        self.timeout = timeout
        self._log: Callable[[Dict[str, Any]], None] = log or (lambda record: None)
        self.apps: List[str] = []
        self._infra: Dict[str, McpProcess] = {}
        self._agent: Dict[str, McpProcess] = {}
        self._can_advance: Dict[str, bool] = {}
        self._agent_tools: Dict[str, Dict[str, Any]] = {}
        self._routers: Dict[str, McpProcess] = {}
        # The Apps that are services at an address (served.py), and those of them this run started.
        self.served: Dict[str, Served] = {}
        self._started: Dict[str, Any] = {}
        self._served_versions: Dict[str, Any] = {}

    def registry_name(self) -> Optional[str]:
        """The registry in use, as a path inside the runtime checkout when it is one."""
        if self.registry is None:
            return None
        try:
            return str(self.registry.relative_to(self.runtime_root))
        except ValueError:
            return str(self.registry)

    def set_log(self, log: Callable[[Dict[str, Any]], None]) -> None:
        """Where every Infra operation is reported."""
        self._log = log

    # -- starting and stopping ---------------------------------------------

    def _open(self, app: str, role: str) -> Any:
        if app in self.served:
            return self._open_served(self.served[app], role)
        argv = [self.node, str(self.server), "--app", app, "--role", role, "--run", self.run_id,
                "--state-dir", str(self.state_dir), "--registry", str(self.registry)]
        process = McpProcess(argv, name=f"{app}/{role}", timeout=self.timeout, cwd=str(self.runtime_root))
        try:
            process.initialize()
        except McpError as exc:
            process.close()
            raise WorldError(str(exc)) from exc
        return process

    def _open_served(self, served: Served, role: str) -> McpHttp:
        """A connection to an App that is a service. One the run started is
        waited for: it is asked until it answers or its time is over."""
        name = served.tokens[0 if role == "infra" else 1]
        token = served.token(role)
        if name and not token:
            raise WorldError(f"App '{served.app}' is served with a token for its {role} connection, and the "
                             f"variable {name} is not set")
        connection = McpHttp(served.url(role), name=f"{served.app}/{role}", timeout=self.timeout, token=token)
        child = self._started.get(served.app)
        until = time.monotonic() + (served.ready if child is not None else 0)
        while True:
            try:
                greeted = connection.initialize()
                break
            except McpError as exc:
                gone = child is not None and child[0].poll() is not None
                if gone or getattr(exc, "refused", False) or time.monotonic() >= until:
                    said = self._served_output(served.app)
                    raise WorldError(
                        (f"the service of App '{served.app}' ended before it answered" if gone else str(exc))
                        + (f". It printed: {said}" if said else "")) from exc
                time.sleep(0.2)
        if role == "infra":
            self._served_versions[served.app] = (greeted.get("serverInfo") or {}).get("version") \
                if isinstance(greeted, dict) else None
        return connection

    def _served_output(self, app: str) -> str:
        child = self._started.get(app)
        try:
            return child[1].read_text(encoding="utf-8", errors="replace").strip()[-600:] if child else ""
        except OSError:
            return ""

    def start(self, apps: Sequence[str], served: Optional[Dict[str, Served]] = None) -> None:
        """Open the Infra connection of every App. The first Infra connection
        creates the App's state for this run; Agent connections are opened by
        `open_agent` once the task's data is loaded. An App of `served` is a
        service at an address, started here when the task says how."""
        if self._infra:
            raise WorldError("the world is already started")
        self.served = dict(served or {})
        local = [app for app in apps if app not in self.served]
        if self.registry is None:
            self.registry = find_registry(self.runtime_root, local)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.apps = list(apps)
        try:
            for app in self.apps:
                if app in self.served and self.served[app].start:
                    try:
                        self._started[app] = launch(self.served[app], self.run_id, self.state_dir)
                    except OSError as exc:
                        raise WorldError(f"the service of App '{app}' could not be started "
                                         f"({self.served[app].start[0]}: {exc})") from exc
                connection = self._open(app, "infra")
                self._infra[app] = connection
                self._can_advance[app] = any(t.get("name") == ADVANCE for t in connection.list_tools())
        except McpError as exc:
            self.close()
            raise WorldError(str(exc)) from exc
        except Exception:
            self.close()
            raise

    def app_versions(self) -> Dict[str, Any]:
        """Each App's version, as the registry in use lists it."""
        if self.registry is None:
            raise WorldError("the world is not started")
        listed = json.loads(self.registry.read_text(encoding="utf-8")).get("apps") or []
        versions = {item.get("app_id"): item.get("version") for item in listed if isinstance(item, dict)}
        # A served App is not the registry's: its version is what the service said of itself.
        return {**versions, **self._served_versions}

    def open_agent(self) -> None:
        """Open the Agent connections and read which tools the policy allows."""
        try:
            for app in self.apps:
                if app in self._agent:
                    continue
                connection = self._open(app, "agent")
                self._agent[app] = connection
            self.refresh_agent_tools()
        except McpError as exc:
            raise WorldError(str(exc)) from exc

    def refresh_agent_tools(self) -> None:
        self._agent_tools = {}
        for app in self.apps:
            for tool in self._agent[app].list_tools():
                self._agent_tools[tool["name"]] = {**tool, "app": app}

    def start_messaging(self, publishers: Sequence[Dict[str, Any]]) -> None:
        """Start Messaging for the run's publishers. Called after the task's
        data is loaded: Messaging binds each receiving App as it finds it, and
        refuses to deliver once that App has been reloaded or reset.
        """
        if not publishers:
            return
        if self._routers:
            raise WorldError("Messaging is already started")
        service = self.runtime_root / ROUTER
        if not service.exists():
            raise WorldError(f"this runtime has no Messaging module ({ROUTER})")
        registry = self.registry_name()
        if registry is None or Path(registry).is_absolute():
            raise WorldError("Messaging reads the registry by its path inside the runtime checkout; "
                             f"{self.registry} is outside {self.runtime_root}")
        config = self.state_dir / "messaging.config.json"
        config.write_text(json.dumps({
            "schema_version": 2, "registry": registry, "authentication": {"mode": "trusted-stdio"},
            "publishers": list(publishers),
        }), encoding="utf-8")
        for publisher in publishers:
            name = publisher["app_id"]
            argv = [self.node, str(service), "--config", str(config), "--publisher", name,
                    "--run", self.run_id, "--state-dir", str(self.state_dir)]
            process = McpProcess(argv, name=f"messaging/{name}", timeout=self.timeout, cwd=str(self.runtime_root))
            self._routers[name] = process
            try:
                process.initialize()
                tools = [tool.get("name") for tool in process.list_tools()]
            except McpError as exc:
                raise WorldError(f"Messaging did not start for publisher '{name}': {exc}") from exc
            if PUBLISH not in tools:
                raise WorldError(f"publisher '{name}' declares nothing it publishes, so Messaging gives it no {PUBLISH}")

    def publish(self, publisher: str, request_id: str, message: Dict[str, Any]) -> Dict[str, Any]:
        """Have `publisher` send one message through Messaging and return the
        receipt. The receiving App commits it at its own clock, so the caller
        brings the Apps to the message's time first. Anything but a committed
        receipt stops the run: after a refusal Messaging itself halts the run,
        and after an unconfirmed delivery the receiver's state is not known.
        """
        if publisher not in self._routers:
            raise WorldError(f"'{publisher}' is not a publisher of this run")
        note = {"operation": PUBLISH, "publisher": publisher, "request_id": request_id}
        try:
            result = self._routers[publisher].call(PUBLISH, {"request_id": request_id, "message": message})
        except McpError as exc:
            self._log({**note, "status": TRANSPORT_ERROR, "message": str(exc)})
            raise WorldError(str(exc)) from exc
        # The receipt holds no message body; it is kept whole.
        self._log({**note, **result})
        if result.get("status") != "committed":
            raise WorldError(
                f"message '{request_id}' from {publisher} was not delivered: {result.get('status')}: "
                f"{result.get('code', '')} {result.get('reason') or ''}".rstrip()
            )
        return result

    def close(self) -> None:
        for connection in list(self._routers.values()) + list(self._agent.values()) + list(self._infra.values()):
            connection.close()
        self._routers, self._agent, self._infra = {}, {}, {}
        # The services this run started are ended, each with what it started.
        for child, _ in self._started.values():
            if child.poll() is None:
                try:
                    os.killpg(child.pid, signal.SIGTERM)
                    child.wait(timeout=5)
                except (OSError, subprocess.TimeoutExpired):
                    try:
                        os.killpg(child.pid, signal.SIGKILL)
                    except OSError:
                        pass
                    child.wait(timeout=5)
        self._started = {}

    # -- Infra operations ---------------------------------------------------

    def _infra_call(self, app: str, tool: str, arguments: Optional[Dict[str, Any]] = None,
                    note: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        if app not in self._infra:
            raise WorldError(f"App '{app}' is not part of this run")
        try:
            result = self._infra[app].call(tool, arguments or {})
        except McpError as exc:
            self._log({"app": app, "operation": tool, **(note or {}), "status": TRANSPORT_ERROR, "message": str(exc)})
            raise WorldError(str(exc)) from exc
        if tool != "env.snapshot":
            kept = {k: result[k] for k in ("status", "message", "version", "duplicate", "advanced", "previous_virtual_now",
                                           "virtual_now", "event_id", "loaded", "reset_scope") if k in result}
            self._log({"app": app, "operation": tool, **(note or {}), **kept})
        return result

    def snapshot(self, app: str) -> Dict[str, Any]:
        """The App's whole state, as Core holds it: data, clock, receipts, audit."""
        result = self._infra_call(app, "env.snapshot")
        if result.get("status") != "ok":
            raise WorldError(f"{app}: snapshot failed: {result.get('status')} {result.get('message', '')}")
        return result

    def clock(self, app: str) -> str:
        return self.snapshot(app)["snapshot"]["virtual_now"]

    def clocks(self) -> Dict[str, str]:
        return {app: self.clock(app) for app in self.apps}

    def load(self, app: str, load: Dict[str, Any], virtual_now: str) -> Dict[str, Any]:
        """Replace the App's data with the task's and set its starting time."""
        arguments = {key: load[key] for key in ("data", "binding", "policies", "bundle") if load.get(key) is not None}
        arguments.update({
            "expected_version": self.snapshot(app)["version"], "virtual_now": virtual_now, "request_id": "task-load",
        })
        result = self._infra_call(app, "env.load_seed", arguments, {"virtual_now": virtual_now})
        if result.get("status") != "ready":
            raise WorldError(f"{app}: the task's data was not accepted: {result.get('status')}: {result.get('message', '')}")
        return result

    def apply_event(self, app: str, event: Dict[str, Any],
                    may_be_refused: Optional[Sequence[str]] = None) -> Dict[str, Any]:
        """Apply one scripted event. The App's clock moves to the event's time.
        With `may_be_refused`, an event the App itself refuses (what it is
        about is not there, or no longer open) is handed back as refused, with
        nothing changed, instead of stopping the run: for any refusal of the
        App's own when the list is empty, else for the statuses it names."""
        arguments = {"expected_version": self.snapshot(app)["version"], "event": event}
        result = self._infra_call(app, "env.apply_event", arguments, {"event_id": event.get("event_id"), "at": event.get("at")})
        status = result.get("status")
        if may_be_refused is not None and isinstance(status, str) and status not in NOT_THE_APPS_REFUSAL \
                and status not in ("committed", TRANSPORT_ERROR) and (not may_be_refused or status in may_be_refused):
            return result
        if result.get("status") != "committed":
            raise WorldError(
                f"{app}: event '{event.get('event_id')}' at {event.get('at')} was not applied: "
                f"{result.get('status')}: {result.get('message', '')}"
            )
        return result

    def advance_all(self, to: str, label: str) -> Dict[str, Dict[str, Any]]:
        """Bring every App to the instant `to` and confirm it.

        Nothing is rolled back when one App fails: the Apps that did advance
        stay advanced, and BarrierError tells the caller to keep the run paused.
        `label` makes the request ids, so a retry after an unconfirmed reply
        repeats the same request.
        """
        target = instant(to)
        receipts: Dict[str, Dict[str, Any]] = {}
        problems: List[str] = []
        for app in self.apps:
            try:
                now = self.snapshot(app)
                current = instant(now["snapshot"]["virtual_now"])
                if current > target:
                    problems.append(f"{app} is already at {now['snapshot']['virtual_now']}, later than {to}")
                    continue
                if not self._can_advance[app]:
                    if current == target:
                        receipts[app] = {"status": "unchanged", "virtual_now": now["snapshot"]["virtual_now"]}
                        continue
                    problems.append(
                        f"{app} is at {now['snapshot']['virtual_now']} and this runtime has no {ADVANCE} "
                        "(it needs public runtime 1.6.0 or later)"
                    )
                    continue
                result = self._infra_call(app, ADVANCE, {
                    "request_id": f"{label}:{app}", "expected_version": now["version"], "virtual_now": to,
                }, {"to": to})
                receipts[app] = result
                if result.get("status") != "committed":
                    problems.append(f"{app}: {result.get('status')}: {result.get('message', '')}")
            except WorldError as exc:
                problems.append(f"{app}: {exc}")
        # Read every clock back: an acknowledgement describes the request, the
        # snapshot describes the App.
        if not problems:
            for app in self.apps:
                try:
                    seen = self.clock(app)
                except WorldError as exc:
                    problems.append(f"{app}: its clock could not be read back ({exc})")
                    continue
                if instant(seen) != target:
                    problems.append(f"{app} shows {seen} after advancing to {to}")
        if problems:
            self._log({"operation": "barrier", "to": to, "label": label, "status": "failed", "problems": problems})
            raise BarrierError(f"the Apps are not all at {to}: " + "; ".join(problems))
        self._log({"operation": "barrier", "to": to, "label": label, "status": "ok"})
        return receipts

    def reset_all(self) -> None:
        """Return every App to the loaded task data and starting time.

        Core clears the App's audit and receipts on reset; take snapshots first.
        """
        for app in self.apps:
            result = self._infra_call(app, "env.reset", {"expected_version": self.snapshot(app)["version"]})
            if result.get("status") != "ready":
                raise WorldError(f"{app}: reset failed: {result.get('status')}: {result.get('message', '')}")

    # -- the agent's side ----------------------------------------------------

    def agent_tools(self) -> List[Dict[str, Any]]:
        """The business tools the agent may call, across all Apps, as Core lists them."""
        return [dict(tool) for tool in self._agent_tools.values()]

    def agent_call(self, tool: str, arguments: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Run one tool call of the agent on the App's Agent connection.

        A tool the agent was not given is answered here without reaching an
        App. When the App does not answer, the status is TRANSPORT_ERROR: that
        is a failure of the equipment, and whether the call took effect is not
        known.
        """
        known = self._agent_tools.get(tool)
        if known is None:
            return {"status": "unknown_tool", "message": f"There is no tool named '{tool}'.", "applied": False}
        try:
            return self._agent[known["app"]].call(tool, arguments or {})
        except McpError as exc:
            return {"status": TRANSPORT_ERROR, "message": str(exc)}
