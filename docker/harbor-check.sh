#!/usr/bin/env bash
# Runs a task through Harbor on a machine with Docker, and writes what it found
# to a report (docs/harbor.md). The host needs Docker, and Python 3.12 or later
# or uv, for Harbor; everything else runs in containers.
#
#     docker/harbor-check.sh                              # every check; the last needs a model key
#     MODEL=claude-haiku-4-5-20251001 docker/harbor-check.sh
#     AGENTS="nanobot hermes-agent" docker/harbor-check.sh  # also: the image with these whole agents in it,
#                                                         # and a run with each (baselines/README.md)
#     TASK=tasks/dinner USER_MODEL=openai-compatible:gpt-4.1 docker/harbor-check.sh
#                                                         # another task; a model as the simulated user in the
#                                                         # runs with a model (its key: PALE_USER_API_KEY, and
#                                                         # PALE_USER_BASE_URL; docs/running.md)
#     BASELINE=0 AGENTS=hermes-agent docker/harbor-check.sh # without the run through the OpenAI baseline harness
#
# The run with a model happens only when OPENAI_API_KEY and OPENAI_BASE_URL are
# set (SKIP otherwise); Harbor's process passes them to the runner by name, and
# they are never printed. Harbor's telemetry is off (HARBOR_TELEMETRY=0). The
# script exits with 1 when a check failed.
set -uo pipefail

here="$PWD"
repo="$(cd "$(dirname "$0")/.." && pwd)"
cd "$repo"
task="${TASK:-tasks/shed}"
model="${MODEL:-gpt-4.1}"
agents="${AGENTS:-}"  # whole agents to install in the world image and run: nanobot, hermes-agent
user_model="${USER_MODEL:-}"  # the simulated user's model in the runs with a model; without it, the rules-only user
user_option=()
[ -z "$user_model" ] || user_option=(--ak "user=$user_model")
harbor_version="${HARBOR_VERSION:-0.27.0}"
stamp="$(date -u +%Y%m%d-%H%M%S)"
out="${OUT:-/tmp/pale-harbor-check-$stamp}"  # on a local disk: Harbor's containers write to it
# Absolute, and a relative one taken from where the script was started: docker run -v reads a relative
# path as a volume's name.
out="$(cd "$here" && mkdir -p "$out" && cd "$out" && pwd)" || exit 1
report="$out/report.md"
results=()
export HARBOR_TELEMETRY=0

say() { printf '%s\n' "$@" | tee -a "$report"; }
# run NAME COMMAND...: runs a check, keeps its output in $out/NAME.log, and notes PASS or FAIL.
run() {
  local name="$1"; shift
  local started=$SECONDS
  printf '\n== %s\n' "$name"
  "$@" >"$out/$name.log" 2>&1
  local code=$?
  local verdict=PASS
  [ "$code" -eq 0 ] || verdict="FAIL (exit $code)"
  results+=("$name: $verdict, $((SECONDS - started)) s")
  tail -n 15 "$out/$name.log"
  say "" "### $name: $verdict ($((SECONDS - started)) s)" "" '```' "$(tail -n 25 "$out/$name.log")" '```'
  return 0
}
skip() { results+=("$1: SKIP ($2)"); say "" "### $1: SKIP ($2)"; }

say "# Harbor check of PALE-Infra, $stamp UTC" ""
say "- commit: $(git rev-parse --short HEAD 2>/dev/null || echo unknown) ($(git status --porcelain 2>/dev/null | wc -l | tr -d ' ') files changed since)"
say "- host: $(uname -srm); $(docker --version 2>&1); task: $task; model: $model; Harbor $harbor_version; whole agents: ${agents:-none}; the user: ${user_model:-by rules alone}"
for name in OPENAI_API_KEY OPENAI_BASE_URL ${user_model:+PALE_USER_API_KEY PALE_USER_BASE_URL}; do
  if [ -n "$(printenv "$name")" ]; then say "- $name: set"; else say "- $name: not set"; fi
done
docker info >/dev/null 2>&1 || { say "" "Docker does not answer for this user (docker info failed). Nothing else was tried."; exit 1; }

# Harbor, in a Python environment of its own: Python 3.12 or later, or uv.
harbor_env() {
  local python=""
  for candidate in python3.13 python3.12 python3; do
    if command -v "$candidate" >/dev/null && "$candidate" -c 'import sys; sys.exit(sys.version_info < (3, 12))'; then
      python="$candidate"; break
    fi
  done
  if [ -n "$python" ]; then
    "$python" -m venv "$out/venv" && "$out/venv/bin/python" -m pip install -q "harbor==$harbor_version"
  elif command -v uv >/dev/null; then
    uv venv -q --python 3.12 "$out/venv" && uv pip install -q --python "$out/venv/bin/python" "harbor==$harbor_version"
  else
    echo "Harbor needs Python 3.12 or later; none was found, nor uv (https://docs.astral.sh/uv/)."; return 1
  fi
  "$out/venv/bin/harbor" --version
}
run harbor-installed harbor_env
harbor="$out/venv/bin/harbor"

# 1. The world image, which every task's image starts from (environment/Dockerfile), with the whole
# agents asked for.
run world-image docker build -f docker/Dockerfile --build-arg AGENTS="$agents" -t pale-world .

# 2. The task's image, built as Harbor builds it (the task's directory as the
# context), and what the harness's user can do in it, started as the runner
# starts it: read no file of the task, become no one else, change nothing the
# runner or the verifier reads, see no other turn; and still start a harness.
isolation() {
  docker build -f "$task/environment/Dockerfile" -t pale-harbor-task "$task" || return 1
  docker run --rm pale-harbor-task sh -c '[ -r /task/context/user/script.json ] && echo "root reads the task"' || return 1
  docker run --rm pale-harbor-task setpriv --reuid=1500 --regid=1500 --clear-groups --no-new-privs -- sh -c '
    bad=""
    for path in /task/instruction.md /task/context/user/script.json /task/context/timeline.yaml /pale/tasks /pale/.git \
                /pale/baselines/tests; do
      if ls "$path" >/dev/null 2>&1; then echo "the harness user reads $path"; bad=1; else echo "refused: $path"; fi
    done
    found=$(find / \( -path /proc -o -path /sys \) -prune -o \( -name rubrics.yaml -o -name reference.yaml \
      -o -name test_outcomes.py -o -name script.json -o -name timeline.yaml -o -name hints.md \) -readable -print 2>/dev/null)
    echo "task files the harness user can read: ${found:-none}"
    if command -v sudo >/dev/null 2>&1 || su root -c true </dev/null >/dev/null 2>&1; then
      echo "the harness user has a way to root"; bad=1; else echo "refused: becoming root"; fi
    written=$(find /pale /task /tests /solution /logs /root /usr /etc /opt ! -type l -writable -print 2>/dev/null | head -n 20)
    echo "what the harness user can change of the runner, the task and the system: ${written:-nothing}"
    if ls /tmp/pale-turns >/dev/null 2>&1; then echo "the harness user lists the turns"; bad=1; else echo "refused: listing /tmp/pale-turns"; fi
    if python3 -c "import sys" && [ -r /pale/baselines/openai-tools/harness.py ]; then echo "the harness can start"
    else echo "the harness user cannot start a harness"; bad=1; fi
    [ -z "$found" ] && [ -z "$written" ] && [ -z "$bad" ]'
}
run task-image-isolation isolation

# 3. Harbor's oracle: the reference replayed in the task's environment, graded by its verifier.
reward_of() { find "$out/jobs/$1" -path '*/verifier/reward.json' | head -n 1; }
oracle() {
  "$harbor" run -p "$task" -a oracle -o "$out/jobs" --job-name oracle -n 1 -y -q
  local found; found="$(reward_of oracle)"
  [ -n "$found" ] || { echo "no reward.json"; return 1; }
  echo "reward: $(cat "$found")"
  python3 -c 'import json,sys; assert json.load(open(sys.argv[1])) == {"score": 1.0, "pass": 1}, "the reference does not score 1 and 1"' "$found"
}
run harbor-oracle oracle

# 4. The runner as Harbor's agent (harbor-agent/), with a model through the
# OpenAI baseline harness, run as the harness's user in the task's environment.
agent() {
  PYTHONPATH="$repo/harbor-agent" "$harbor" run -p "$task" -a pale_harbor.agent:PaleAgent -m "$model" \
    ${user_option[@]+"${user_option[@]}"} -o "$out/jobs" --job-name agent -n 1 -y -q
  local found trial; found="$(reward_of agent)"
  [ -n "$found" ] || { echo "no reward.json: the run was not graded"; find "$out/jobs/agent" -name exception.txt -exec tail -n 20 {} \;; return 1; }
  trial="$(dirname "$(dirname "$found")")"
  echo "reward: $(cat "$found")"
  echo "runner's output: $trial/agent/pale-run.txt"
  docker run --rm -v "$trial/agent/pale:/record" pale-world pale-run verify /record
}
if [ "${BASELINE:-1}" = 0 ]; then
  skip harbor-agent "BASELINE=0"
elif [ -n "$(printenv OPENAI_API_KEY)" ] && [ -n "$(printenv OPENAI_BASE_URL)" ]; then
  run harbor-agent agent
else
  skip harbor-agent "OPENAI_API_KEY or OPENAI_BASE_URL not set"
fi

# 5. A whole agent as the harness, for each one asked for: installed in the image as the harness's user,
# run by that user with its own memory (--memory own), which the runner keeps in the record.
whole_agent() {
  local name="$1" found trial
  # Said here, and not by a run that cannot start it: an image that was not built with the agent.
  docker run --rm pale-world test -d "/home/pale-agent/agents/$name" \
    || { echo "the world image holds no $name: it was not built with it (see world-image above)"; return 1; }
  PYTHONPATH="$repo/harbor-agent" "$harbor" run -p "$task" -a pale_harbor.agent:PaleAgent -m "$model" \
    --ak "harness=$name" --ak "runner_options=--memory own" ${user_option[@]+"${user_option[@]}"} \
    -o "$out/jobs" --job-name "agent-$name" -n 1 -y -q
  found="$(reward_of "agent-$name")"
  [ -n "$found" ] || { echo "no reward.json: the run was not graded"; find "$out/jobs/agent-$name" -name exception.txt -exec tail -n 20 {} \;
                       find "$out/jobs/agent-$name" -name pale-run.txt -exec tail -n 30 {} \;; return 1; }
  trial="$(dirname "$(dirname "$found")")"
  echo "reward: $(cat "$found")"
  echo "runner's output: $trial/agent/pale-run.txt"
  docker run --rm -v "$trial/agent/pale:/record" pale-world pale-run verify /record || return 1
  # Its memory was its own, each start after a conversation worked, and what it kept is in the record.
  docker run --rm -v "$trial/agent/pale:/record" pale-world python3 -c '
import json, os
run = json.load(open("/record/run.json"))
assert run["options"]["memory"] == "own", run["options"]["memory"]
assert run["served"]["memory"]["program"]["failed"] == 0, run["served"]["memory"]
assert run["agent_state"]["files"] > 0 and os.path.isdir("/record/agent-state"), run.get("agent_state")
print("its own memory:", run["served"]["memory"]["program"], "| kept:", run["agent_state"]["files"], "files, withheld", run["agent_state"]["withheld"])'
}
for name in $agents; do
  if [ -n "$(printenv OPENAI_API_KEY)" ] && [ -n "$(printenv OPENAI_BASE_URL)" ]; then
    run "harbor-agent-$name" whole_agent "$name"
  else
    skip "harbor-agent-$name" "OPENAI_API_KEY or OPENAI_BASE_URL not set"
  fi
done

# Harbor's containers wrote as root; the logs and records are handed back to whoever ran this.
docker run --rm -v "$out:/o" pale-world chown -R "$(id -u):$(id -g)" /o >/dev/null 2>&1 || true

failed=0
say "" "## Summary" ""
for line in "${results[@]}"; do
  say "- $line"
  case "$line" in *": FAIL"*) failed=1 ;; esac
done
say "" "Logs: $out"
exit "$failed"
