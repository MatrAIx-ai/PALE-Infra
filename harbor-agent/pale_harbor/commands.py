"""What PALE's agent for Harbor runs in a task's environment, and what it
reads back. The standard library only, so that the runner's tests check it
without Harbor (runner/tests/test_harbor_agent.py).

The environment is the task's image (environment/Dockerfile): the world image
with the task in TASK, root's alone, and a user AGENT_USER for the harness
(docker/harbor-task.sh). The runner runs as root; it starts the harness once
per turn as AGENT_USER, who cannot read the task, the record or the Apps'
state, and reaches the Apps only through the turn's MCP server.
"""

from __future__ import annotations

import json
import shlex
from typing import Any, Dict, Mapping, Optional

VERSION = "0.1"
TASK = "/task"               # where the task's image holds the task
RECORD = "/logs/agent/pale"  # the run's record; tests/test.sh grades it (task.toml, [verifier.env])
TURNS = "/tmp/pale-turns"    # where the runner makes each turn's folder
AGENT_USER, AGENT_UID = "pale-agent", 1500
# The keys, brought as a file root alone can read (Harbor's upload), read by the run script and removed before
# anything else runs: passed as `exec` env they would be on the host's command line (`docker compose exec -e`).
KEYS = "/root/.pale-keys"
# Harbor makes these world-writable when the environment starts; the harness must not write there.
LOGS = ("/logs", "/logs/agent", "/logs/verifier", "/logs/artifacts")
# Every process the caller may signal, ended. Run as AGENT_USER it ends that user's processes; as root,
# every process of the container but its first (when Harbor cancels a run, the runner too).
KILL_ALL = "python3 -c 'import os, signal; os.kill(-1, signal.SIGKILL)' 2>/dev/null || true"

# Harnesses of this repository, by name. `{model}` is the model Harbor was given (-m). The whole agents
# are in the image only when it was built with them (docker/Dockerfile, AGENTS), in AGENT_USER's home
# (docker/agents.sh); they keep a memory of their own with the runner's option `--memory own`.
AGENTS = f"/home/{AGENT_USER}/agents"
HARNESSES = {
    "openai-tools": "python3 /pale/baselines/openai-tools/harness.py --model {model}",
    "nanobot": f"{AGENTS}/nanobot/.venv/bin/python /pale/baselines/nanobot/harness.py --model {{model}}",
    "hermes-agent": f"env PALE_HERMES={AGENTS}/hermes-agent python3 /pale/baselines/hermes-agent/harness.py "
                    "--model {model}",
}

# Variables passed from Harbor's environment to the runner, when they are set:
# the keys and addresses of the agent's, the user's and the judge's models.
FORWARDED = ("OPENAI_API_KEY", "OPENAI_BASE_URL", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "VOYAGE_API_KEY",
             "PALE_USER_MODEL", "PALE_USER_REVIEW_MODEL", "PALE_USER_BASE_URL", "PALE_USER_API_KEY")

# setup() runs this as root: is the environment a task's image of the world image?
SETUP_CHECK = " && ".join([
    "command -v pale-run >/dev/null",
    "command -v setpriv >/dev/null",
    f'[ "$(id -u {AGENT_USER})" = {AGENT_UID} ]',
    f'[ "$(stat -c %u:%a {TASK})" = 0:700 ]',  # root's alone; stat does not follow a link
    f"[ -f {TASK}/instruction.md ]",
])


def flag(value: Any) -> bool:
    """An agent kwarg read as yes or no (Harbor may pass it as text)."""
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


def harness_command(harness: str, model: Optional[str], command: Optional[str] = None) -> str:
    """The command the runner starts each turn (after `exec:`): the harness,
    run as AGENT_USER with no way back to root."""
    template = command or HARNESSES.get(harness)
    if not template:
        raise ValueError(f"harness '{harness}': one of {', '.join(sorted(HARNESSES))}, or give harness_command")
    if "{model}" in template:
        if not model:
            raise ValueError(f"harness '{harness}' needs a model: give -m")
        template = template.replace("{model}", shlex.quote(model))
    return (f"setpriv --reuid={AGENT_UID} --regid={AGENT_UID} --clear-groups --no-new-privs -- "
            f"env HOME=/home/{AGENT_USER} {template}")


def keys_file(values: Mapping[str, str]) -> str:
    """The file of KEYS: one shell assignment a line, each value quoted."""
    return "".join(f"{name}={shlex.quote(value)}\n" for name, value in sorted(values.items()))


def run_script(harness: str, user: Optional[str] = None, hint: bool = False, seed: Optional[int] = None,
               options: str = "", keys: bool = False) -> str:
    """The shell script run() executes as root. Everything the runner writes
    while the harness runs is root's alone (umask 077), and the log folders
    Harbor made world-writable are root's again; the turn's files are handed to
    AGENT_USER (PALE_TURN_OWNER), whose processes the runner ends after every
    turn. Once the runner has ended, every process of AGENT_USER is ended once
    more, and the record is made readable, for Harbor to collect.
    `options` are more of pale-run run's options, as written (--memory ...).
    `keys`: read the keys from KEYS, then remove it, before anything else."""
    words = ["pale-run", "run", TASK, "--agent", f"exec:{harness}", "--out", RECORD]
    if user:
        words += ["--user", user]
    if hint:
        words.append("--hint")
    if seed is not None:
        words += ["--seed", str(int(seed))]
    # More options are words of the runner's command line and nothing else: root's shell reads this line.
    line = " ".join(shlex.quote(word) for word in [*words, *shlex.split(options)])
    return "\n".join([
        "set -u",
        # Read into the shell, removed, and only then taken as settings: the file is gone before anything
        # else runs, also when it cannot be read as a shell reads it (a shell may end at once on that).
        *([f'keys="$(cat {KEYS})"; got=$?; rm -f {KEYS}; [ $got -eq 0 ] && [ ! -e {KEYS} ] || exit 1; '
           'set -a; eval "$keys" || exit 1; set +a; unset keys'] if keys else []),
        f"for dir in {' '.join(LOGS)}; do [ ! -d \"$dir\" ] || chmod 0755 \"$dir\" || exit 1; done",
        f"install -d -m 0711 {TURNS} || exit 1",
        "umask 077",
        f"export PALE_TURN_DIR={TURNS} PALE_TURN_OWNER={AGENT_UID}:{AGENT_UID}",
        f"{line}",
        "code=$?",
        f"setpriv --reuid={AGENT_UID} --regid={AGENT_UID} --clear-groups -- {KILL_ALL}",
        f"chmod -R a+rX {RECORD} 2>/dev/null",
        "exit $code",
    ])


def forwarded(*sources: Mapping[str, str]) -> Dict[str, str]:
    """The FORWARDED variables, from the first source that has each."""
    out: Dict[str, str] = {}
    for name in FORWARDED:
        for source in sources:
            if source.get(name):
                out[name] = source[name]
                break
    return out


def summary(run: Optional[Mapping[str, Any]], code: int) -> Dict[str, Any]:
    """What Harbor's AgentContext gets from the run's run.json: token counts
    (all input, the cached and the cache-written parts included, as Harbor
    counts them) and what the run
    came to. With no run.json the runner did not get as far as a record."""
    if not run:
        return {"metadata": {"pale": {"record": None, "exit": code}}}
    totals: Dict[str, float] = {}
    for session in run.get("sessions") or []:
        for key, value in (session.get("usage") or {}).items():
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                totals[key] = totals.get(key, 0) + value
    cached = int(totals.get("cache_read_input_tokens", 0))
    written = int(totals.get("cache_creation_input_tokens", 0))  # input as well, at its own price
    out: Dict[str, Any] = {"metadata": {"pale": {
        "record": RECORD, "exit": code, "status": run.get("status"), "faults": run.get("faults") or [],
        "sessions": len(run.get("sessions") or []), "sessions_not_run": run.get("sessions_not_run") or [],
        "agent": run.get("agent")}}}
    if "input_tokens" in totals or cached or written:
        out["n_input_tokens"] = int(totals.get("input_tokens", 0)) + cached + written
        out["n_cache_tokens"] = cached
    if "output_tokens" in totals:
        out["n_output_tokens"] = int(totals["output_tokens"])
    if "cost_usd" in totals:
        out["cost_usd"] = float(totals["cost_usd"])
    return out


def read_json(text: Optional[str]) -> Optional[Dict[str, Any]]:
    try:
        value = json.loads(text or "")
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def tail(*texts: Optional[str], keep: int = 2000) -> str:
    return "\n".join(text for text in texts if text)[-keep:]
