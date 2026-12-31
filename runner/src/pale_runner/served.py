"""An App that is a service: reached at an address, not started by the runner as a process of the runtime.

Most Apps are the public runtime's: the runner starts each as a process and
speaks MCP with it over stdio (world.py). An App may instead be a service that
answers MCP over HTTP, on this machine or in a container beside the task's.
The timeline says where:

    served:
      ledger:
        infra: http://127.0.0.1:8931/infra        # the connection that loads, moves the clock, takes snapshots
        agent: http://127.0.0.1:8931/agent        # the connection that has the tools the policy allows
        start: [node, environment/ledger/server.cjs, --port, "8931"]   # optional: the runner starts and stops it
        ready: 30                                 # optional: seconds to wait for its first answer

Either address may be a mapping with a token, named by the variable that has
it and sent as `Authorization: Bearer`: `infra: {url: ..., token: PALE_LEDGER_INFRA_TOKEN}`.
The token is never written in the task or in the record.

What such an App has to be, for a run to be a run. These are what the runtime's
Core gives every App of the registry, and a service is held to the same:

- **Two connections with different rights.** Infra has `env.load_seed`,
  `env.apply_event`, `env.advance_time`, `env.snapshot` and `env.reset`;
  Agent lists and runs only what the task's policy allows. The agent under
  test is never given either address: its calls go through the runner.
- **A state that begins with the run.** `env.load_seed` makes the state what
  the task says, whatever the service held before.
- **The run's clock.** The service's time is what `env.advance_time` and the
  events say, never the machine's.
- **The whole state on request.** `env.snapshot` gives data, clock, receipts
  and audit, which the record, the grade and `pale-run verify` are read from.

The address is this machine's, a private one, or a bare name (a service of the
task's `docker-compose.yaml`). An address elsewhere is refused: a run that
needs a service on the internet cannot be repeated, and its state is nobody's
to reset.

What a served App does not have yet: a window on the agent's screen, and a
place among the publishers of Messaging. Both are refused when the task is read.
"""

from __future__ import annotations

import ipaddress
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple
from urllib.parse import urlsplit

KEY = "served"
READY = 30.0  # seconds a service has to give its first answer
ROLES = ("infra", "agent")
# What the service a task starts is told of the run, beside the environment of this process.
RUN_ID, STATE_DIR = "PALE_RUN_ID", "PALE_STATE_DIR"


@dataclass(frozen=True)
class Served:
    app: str
    infra: str  # the address of each connection
    agent: str
    tokens: Tuple[Optional[str], Optional[str]] = (None, None)  # the variables that have the tokens: infra, agent
    start: Tuple[str, ...] = ()  # the command that starts the service, run in the task's folder; empty: it is there
    root: str = ""  # the task's folder
    ready: float = READY

    def url(self, role: str) -> str:
        return self.infra if role == "infra" else self.agent

    def token(self, role: str) -> Optional[str]:
        """The token of a connection, from the variable the task names."""
        name = self.tokens[ROLES.index(role)]
        return os.environ.get(name) if name else None

    def to_dict(self) -> Dict[str, Any]:
        """For the record: where the App was, and no token."""
        return {"infra": self.infra, "agent": self.agent, "started_by_runner": bool(self.start)}


def _near(host: str) -> bool:
    """Whether a host is this machine, a private address or a bare name."""
    if host == "localhost":
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return "." not in host  # a service of the same compose file; a name with a dot is a machine elsewhere
    return address.is_loopback or address.is_private


def _address(raw: Any, at: str, problems: List[str]) -> Tuple[Optional[str], Optional[str]]:
    token = None
    if isinstance(raw, dict):
        unknown = sorted(set(raw) - {"url", "token"})
        if unknown:
            problems.append(f"{at}: unknown keys {unknown}")
        token, raw = raw.get("token"), raw.get("url")
        if token is not None and (not isinstance(token, str) or not token.replace("_", "").isalnum()):
            problems.append(f"{at}: 'token' is the name of the variable that has the token, not the token")
            token = None
    if not isinstance(raw, str):
        problems.append(f"{at}: an address (http://127.0.0.1:8931/infra), or a mapping with 'url' and 'token'")
        return None, None
    parts = urlsplit(raw)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        problems.append(f"{at}: '{raw}' is not an http address")
        return None, None
    if parts.username or parts.password:
        problems.append(f"{at}: an address with no name or password in it; a token is named with 'token'")
        return None, None
    if not _near(parts.hostname):
        problems.append(f"{at}: '{parts.hostname}' is a machine elsewhere. A served App is on this machine or beside "
                        "it (127.0.0.1, a private address, a service of the task's compose file): a run that needs a "
                        "service on the internet cannot be repeated")
        return None, None
    return raw, token


def read_served(raw: Any, apps: Sequence[str], root: Any, where: str, problems: List[str]) -> Dict[str, Served]:
    """`served` of the timeline: for each App that is a service, where it is."""
    if raw is None:
        return {}
    if not isinstance(raw, dict) or not raw:
        problems.append(f"{where}: '{KEY}' is a mapping from an App's id to where it is served")
        return {}
    out: Dict[str, Served] = {}
    for app, item in raw.items():
        at = f"{where}: {KEY}.{app}"
        if app not in apps:
            problems.append(f"{at}: '{app}' is not an App of the task")
            continue
        if not isinstance(item, dict):
            problems.append(f"{at}: a mapping with 'infra' and 'agent', the addresses of the App's two connections")
            continue
        unknown = sorted(set(item) - {"infra", "agent", "start", "ready"})
        if unknown:
            problems.append(f"{at}: unknown keys {unknown}")
        before = len(problems)
        infra, infra_token = _address(item.get("infra"), f"{at}.infra", problems)
        agent, agent_token = _address(item.get("agent"), f"{at}.agent", problems)
        if infra and infra == agent and infra_token == agent_token:
            problems.append(f"{at}: 'infra' and 'agent' are one connection. They differ by address or by token: "
                            "the agent's has only what the policy allows")
        start = item.get("start", [])
        if not isinstance(start, list) or not all(isinstance(word, str) and word for word in start) \
                or ("start" in item and not start):
            problems.append(f"{at}.start: a command as a list of words, run in the task's folder")
            start = []
        ready = item.get("ready", READY)
        if isinstance(ready, bool) or not isinstance(ready, (int, float)) or not 0 < ready <= 600:
            problems.append(f"{at}.ready: seconds to wait for the service, at most 600")
            ready = READY
        if len(problems) == before:
            out[app] = Served(app=app, infra=infra, agent=agent, tokens=(infra_token, agent_token),
                              start=tuple(start), root=str(Path(root).resolve()), ready=float(ready))
    return out


def launch(served: Served, run_id: str, state_dir: Path) -> Tuple[subprocess.Popen, Path]:
    """Start a task's service. What it prints is kept beside the run's state."""
    log = state_dir / f"served-{served.app}.log"
    env = {**os.environ, RUN_ID: run_id, STATE_DIR: str(state_dir)}
    with open(log, "wb") as out:
        child = subprocess.Popen(list(served.start), cwd=served.root, env=env, stdin=subprocess.DEVNULL,
                                 stdout=out, stderr=subprocess.STDOUT, start_new_session=True)
    return child, log
