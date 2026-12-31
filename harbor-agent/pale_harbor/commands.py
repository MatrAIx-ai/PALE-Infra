"""What PALE's agent for Harbor runs in a task's environment, and what it
reads back. The standard library only, so that the runner's tests check it
without Harbor (runner/tests/test_harbor.py).

The environment is the task's image (environment/Dockerfile): the world image
with the task in TASK, root's alone, and a user AGENT_USER for the agent under
test (docker/harbor-task.sh). The runner runs as root, for the whole of the
task. The agent runs as AGENT_USER, who cannot read the task, the record or
the Apps' state, and reaches the Apps only through the runner's MCP server:

- a harness of this repository is started by the runner itself, once per turn;
- an agent of Harbor's (`harbor:<name>`) is started by Harbor's own class for
  it, which agent.py calls for each turn the runner hands out (CONTROL).
"""

from __future__ import annotations

import hashlib
import json
import shlex
from typing import Any, Dict, List, Mapping, Optional, Sequence

VERSION = "0.1"
TASK = "/task"               # where the task's image holds the task
RECORD = "/logs/agent/pale"  # the run's record, once the run is over; tests/test.sh grades it (task.toml, [verifier.env])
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

# Harnesses of this repository, by name: the agents Harbor has none of. `{model}` is the model Harbor was
# given (-m). A whole agent is in the image only when it was built with it (docker/Dockerfile, AGENTS), in
# AGENT_USER's home (docker/agents.sh); it keeps a memory of its own with the runner's option `--memory own`.
AGENTS = f"/home/{AGENT_USER}/agents"
HARNESSES = {
    "openai-tools": "python3 /pale/baselines/openai-tools/harness.py --model {model}",
    "nanobot": f"{AGENTS}/nanobot/.venv/bin/python /pale/baselines/nanobot/harness.py --model {{model}}",
}
# An agent of Harbor's own, by Harbor's name for it: `harness=harbor:hermes`, `harbor:claude-code`, ...
HARBOR = "harbor:"
# The runner's own folder while it runs, root's alone: where agent.py asks it (pale-run control), what it
# prints, and the record as it is written. Not in Harbor's log folders: Harbor moves what an agent's
# folder holds away after every step of a task, and anyone may write there.
STATE = "/run/pale"
CONTROL = f"{STATE}/control"
OUTPUT = f"{STATE}/pale-run.txt"
ANSWER = f"{STATE}/answer.json"
WRITING = f"{STATE}/record"
# The runner's MCP server as Harbor's agents are given it: the bridge (the standard library only, readable
# by AGENT_USER) and the socket the runner serves an outside agent's tools on (pale_runner.outside).
MCP_SERVER = "pale"
MCP_COMMAND = "python3"
MCP_ARGS = ("/pale/runner/src/pale_runner/bridge.py", f"{TURNS}/pale-tools/s")
AGENT_LOGS = "/logs/agent"  # where Harbor's agents write their own logs, as AGENT_USER
# What an agent of Harbor's is given unless the run says otherwise (`agent_kwargs`), so that the task's
# tools are its only way to act, as for every whole agent here (baselines/turns.py). Hermes Agent: of its
# toolsets only the one of the runner's MCP server. With all of them on (a shell, the web, its desktop)
# Harbor's default, a model on the server answered that it had no tools: Hermes shows an MCP server's
# tools through its tool search and not among the others.
# Claude Code: its own tools that reach beyond the task are taken away (a shell, files, the web, agents of
# its own), by the names they have had; the runner's MCP server's stay. So are its own timers
# (ScheduleWakeup, the Cron tools, RemoteTrigger): they run on the machine's clock, not the task's, and one
# is named like the task's `schedule_wakeup`. An agent that set one in a session a notice had opened then
# waited for it until Harbor's time limit (the public project's pull request #282, 2026-12-27).
# mini-swe-agent has a shell and nothing else, by its design, and no setting of it changes that.
SETTINGS = {
    "hermes": {"toolsets": f"mcp-{MCP_SERVER}"},
    "claude-code": {"disallowed_tools": "Bash,BashOutput,KillShell,KillBash,Read,Write,Edit,MultiEdit,NotebookEdit,"
                                        "Glob,Grep,WebFetch,WebSearch,Task,Agent,TodoWrite,"
                                        "ScheduleWakeup,CronCreate,CronDelete,CronList,RemoteTrigger"},
}
OWN = "own"  # the runner's memory that is the agent's own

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
    "command -v setsid >/dev/null",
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


def is_harbor(harness: str) -> bool:
    return harness.startswith(HARBOR)


def harbor_name(harness: str) -> str:
    """Harbor's name for the agent in `harbor:<name>`."""
    name = harness[len(HARBOR):].strip()
    if not name or not all(part.isalnum() for part in name.replace("_", "-").split("-")):
        raise ValueError(f"harness '{harness}': after harbor: comes Harbor's name for an agent, such as "
                         f"{HARBOR}hermes or {HARBOR}claude-code")
    return name


def agent_spec(harness: str, model: Optional[str], command: Optional[str] = None) -> str:
    """The runner's `--agent`: a harness of this repository, which the runner
    starts each turn, or an agent whose turns are taken outside it (Harbor's)."""
    if is_harbor(harness):
        return f"outside:{HARBOR}{harbor_name(harness)}"
    return f"exec:{harness_command(harness, model, command)}"


def _logs(shared: bool) -> List[str]:
    """The log folders Harbor made world-writable are root's again. For an
    agent of Harbor's, which writes its own logs in AGENT_LOGS as AGENT_USER,
    that one stays writable by everyone, but only a file's owner can move or
    remove it there: the record beside those logs stays the runner's."""
    lines = [f"for dir in {' '.join(LOGS)}; do [ ! -d \"$dir\" ] || chmod 0755 \"$dir\" || exit 1; done"]
    if shared:
        lines.append(f"chown root:root {AGENT_LOGS} && chmod 1777 {AGENT_LOGS} || exit 1")
    return lines


def _keys() -> str:
    # Read into the shell, removed, and only then taken as settings: the file is gone before anything
    # else runs, also when it cannot be read as a shell reads it (a shell may end at once on that).
    return (f'keys="$(cat {KEYS})"; got=$?; rm -f {KEYS}; [ $got -eq 0 ] && [ ! -e {KEYS} ] || exit 1; '
            'set -a; eval "$keys" || exit 1; set +a; unset keys')


def runner_line(agent: str, user: Optional[str] = None, hint: bool = False, seed: Optional[int] = None,
                options: str = "") -> str:
    """The runner's command line. `options` are more of pale-run run's
    options, as written (--memory ...): words of that command line and
    nothing else, since root's shell reads this line."""
    words = ["pale-run", "run", TASK, "--agent", agent, "--out", WRITING, "--control", CONTROL]
    if user:
        words += ["--user", user]
    if hint:
        words.append("--hint")
    if seed is not None:
        words += ["--seed", str(int(seed))]
    return " ".join(shlex.quote(word) for word in [*words, *shlex.split(options)])


def start_script(agent: str, user: Optional[str] = None, hint: bool = False, seed: Optional[int] = None,
                 options: str = "", keys: bool = False, shared_logs: bool = False, shell: str = "") -> str:
    """The shell script that starts the runner as root and leaves it running,
    to be driven session by session (CONTROL): it returns once the runner
    answers there, or with 1 when the runner ended before it did.

    Everything the runner writes is root's alone (umask 077, in STATE): the
    record, what it prints, and where it is asked. The log folders Harbor made
    world-writable are root's again; a turn's files are handed to AGENT_USER
    (PALE_TURN_OWNER), whose processes the runner ends after every turn.
    `agent` is the runner's `--agent` (agent_spec); `keys`: read the keys from
    KEYS, then remove it, before anything else; `shared_logs`: AGENT_USER
    writes logs of its own in AGENT_LOGS (_logs); `shell`: what the runner is
    started inside ("Harbor 0.27.0"), which it writes to the record."""
    return "\n".join([
        "set -u",
        *([_keys()] if keys else []),
        *_logs(shared_logs),
        f"install -d -m 0711 {TURNS} || exit 1",
        f"rm -rf {STATE} && install -d -m 0700 {STATE} || exit 1",
        "umask 077",
        f"export PALE_TURN_DIR={TURNS} PALE_TURN_OWNER={AGENT_UID}:{AGENT_UID}"
        + (f" PALE_SHELL={shlex.quote(shell)}" if shell else ""),
        # In a session of its own, with nothing of this shell's: it outlives the command that started it.
        f"setsid {runner_line(agent, user, hint, seed, options)} >{OUTPUT} 2>&1 </dev/null &",
        "runner=$!",
        "for try in $(seq 1 1200); do",
        f"  [ -S {CONTROL}/control ] && exit 0",
        f"  [ -e {CONTROL}/done.json ] && exit 0",
        '  kill -0 "$runner" 2>/dev/null || exit 1',
        "  sleep 0.1",
        "done",
        "exit 1",
    ])


def control_command(operation: str, answer: bool = False) -> str:
    """One question to the runner (pale-run control): `open` lets the next
    session begin, `next` asks what there is to do; `answer`: with the result
    of the turn just taken, brought as the file ANSWER."""
    return (f"pale-run control {CONTROL} {shlex.quote(operation)}" + (f" --answer {ANSWER}" if answer else ""))


def finish() -> str:
    """After the run, as root: every process of AGENT_USER ended, and the
    record put where Harbor collects it and the verifier reads it, readable.
    Whatever is at that path is removed first, a link as the link it is."""
    return "; ".join([
        f"setpriv --reuid={AGENT_UID} --regid={AGENT_UID} --clear-groups -- {KILL_ALL}",
        f"rm -rf {RECORD}",
        f"[ ! -d {WRITING} ] || {{ cp -R {WRITING} {RECORD} && chmod -R a+rX {RECORD}; }}",
    ])


def readable() -> str:
    """What AGENT_USER wrote in AGENT_LOGS, made readable for whoever collects
    Harbor's logs. The record is left as it is."""
    return (f"find {AGENT_LOGS} -mindepth 1 -maxdepth 1 ! -name {RECORD.rsplit('/', 1)[1]} "
            "-exec chmod -R a+rX {} + 2>/dev/null; true")


def reply(text: Optional[str]) -> Dict[str, Any]:
    """The runner's reply: the last line of what `pale-run control` printed
    that is a JSON object with a state. Without one the runner is not there."""
    for line in reversed((text or "").splitlines()):
        value = read_json(line)
        if value and isinstance(value.get("state"), str):
            return value
    return {"state": "gone"}


# Harbor's classes give their agent a turn's text as one variable of the environment (`docker exec -e`), and
# Linux holds one such string to 131072 bytes (MAX_ARG_STRLEN); a longer one fails before the agent starts
# ("Argument list too long"). TOLD_AT_MOST leaves room for the variable's name. MEMORY_LIMIT is what the
# full memory shows at most for these agents, in characters of the recorded items: with it the text of a
# turn stays under the limit for conversations in any script (a character is at most four bytes, and most
# of a record is ASCII), and what does not fit is the oldest tool results, left out and said so.
TOLD_AT_MOST = 130_000
MEMORY_LIMIT = 80_000


def instruction(turn: Mapping[str, Any], resumes: bool) -> tuple:
    """What to tell Harbor's agent for a turn the runner handed out, and
    whether it goes on from where it stopped.

    Within a session, an agent Harbor can resume is resumed and told only
    what is new; any other is started anew each turn and told the
    conversation so far. At the start of a session every agent is told what
    the run's memory gives of the earlier ones (`fresh`): everything by
    default; nothing where remembering is the agent's own (`--memory own`),
    which then begins with the turn alone (`continued`)."""
    if not resumes:
        return turn["fresh"], False
    if turn.get("first"):
        return (turn["continued"] if turn.get("memory") == OWN else turn["fresh"]), False
    return turn["continued"], True


def _text(message: Any) -> str:
    """A step's message as text: a string, or the text parts of a list."""
    if isinstance(message, str):
        return message
    if isinstance(message, list):
        return "\n".join(part.get("text") or "" for part in message
                         if isinstance(part, dict) and part.get("type", "text") == "text")
    return ""


def last_words(trajectory: Mapping[str, Any]) -> str:
    """The text that ends the agent's turn, from the trajectory Harbor wrote
    of it (ATIF): the message of its last step, when that step is the agent's
    and calls no tool. An agent that stopped on a tool call, or said nothing,
    ended its turn without a text, which the runner records as it is."""
    for step in reversed(trajectory.get("steps") or []):
        if not isinstance(step, dict) or step.get("is_copied_context"):
            continue
        if step.get("source") != "agent" or step.get("tool_calls"):
            return ""
        return _text(step.get("message")).strip()
    return ""


# What an agent of Harbor's has in its environment unless the run names the variable itself (--ae).
# Claude Code puts an MCP server's tools behind a search of its own by default (its ToolSearch tool):
# the model is not shown them until it searches. On the server a model searched in one conversation of
# four and called a tool of the task in no other. With the search off they are among its tools, as they
# are for the other agents here (Claude Code's documentation, "Configure tool search").
ENVIRONMENT = {"claude-code": {"ENABLE_TOOL_SEARCH": "false"}}

# An agent whose turn does not end with a text of the model's: where its own log holds what it handed in.
# mini-swe-agent ends by a command, and what that command printed is its answer.
SUBMITS = {"mini-swe-agent": "mini-swe-agent.trajectory.json"}


# What such an agent is told beside the turn, in the words of its own way of ending: how the text that
# ends its turn is given. mini-swe-agent's own instructions have the model end with the bare command, which
# hands in nothing; what the command prints after its first line is what mini-swe-agent hands in.
ENDINGS = {"mini-swe-agent": (
    "How to end your turn here: run one command whose output begins with the line "
    "COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT. Everything that command prints after that line is the text "
    "that ends your turn. For example:\n\n"
    "echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT; cat <<'END_OF_TEXT'\nthe text that ends your turn\nEND_OF_TEXT")}


def told(text: str, agent: str) -> str:
    """The turn's text as Harbor's agent `agent` is given it: with how to end
    a turn with a text, for an agent that does not end one by writing it."""
    return f"{text}\n\n{ENDINGS[agent]}" if agent in ENDINGS else text


def submitted(native: Mapping[str, Any]) -> str:
    """What mini-swe-agent handed in when it ended its run, from its own
    trajectory: `info.submission`, or the content of its closing `exit` message."""
    info = native.get("info") if isinstance(native.get("info"), dict) else {}
    if isinstance(info.get("submission"), str):
        return info["submission"].strip()
    for message in reversed(native.get("messages") or []):
        if isinstance(message, dict) and message.get("role") == "exit":
            return _text(message.get("content")).strip()
    return ""


def digest(trajectory: Mapping[str, Any]) -> str:
    """What was said and done in a trajectory, as one number: two turns do not
    leave the same one, so a trajectory that did not change is not this turn's."""
    said = [[step.get("source"), _text(step.get("message")), len(step.get("tool_calls") or [])]
            for step in trajectory.get("steps") or [] if isinstance(step, dict)]
    return hashlib.sha256(json.dumps(said, ensure_ascii=False).encode("utf-8")).hexdigest()


def usage(input_tokens: Optional[int], cache_tokens: Optional[int], output_tokens: Optional[int],
          cost_usd: Optional[float]) -> Dict[str, Any]:
    """A turn's use as the runner counts it, from Harbor's numbers, whose
    input tokens include the cached ones."""
    out: Dict[str, Any] = {}
    if input_tokens is not None:
        out["input_tokens"] = max(int(input_tokens) - int(cache_tokens or 0), 0)
    if cache_tokens:
        out["cache_read_input_tokens"] = int(cache_tokens)
    if output_tokens is not None:
        out["output_tokens"] = int(output_tokens)
    if cost_usd is not None:
        out["cost_usd"] = float(cost_usd)
    return out


def steps(toml: str) -> int:
    """How many steps a task.toml gives Harbor (`[[steps]]`); 0 for a task run in one go."""
    return sum(1 for line in toml.splitlines() if line.split("#")[0].strip() == "[[steps]]")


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
        # Each failure with its side (environment, agent, gateway, user, runner) and what it said.
        "failures": run.get("failures") or [], "problem": run.get("problem"),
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
