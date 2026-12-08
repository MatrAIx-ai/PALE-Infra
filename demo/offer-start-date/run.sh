#!/usr/bin/env bash
# The demo from start to end: the project's LifePack example on this infrastructure, with the user
# answering by the task's rules.
#
#     demo/offer-start-date/run.sh        # the part that needs no model
#
#     export OPENAI_API_KEY=...
#     export OPENAI_BASE_URL=https://your-server/v1   # a relay or a server of your own; not set: OpenAI's own
#     MODEL=<model> demo/offer-start-date/run.sh               # a run with the tool-calling baseline, here
#     MODEL=<model> AGENT=hermes demo/offer-start-date/run.sh  # with Hermes Agent, through Harbor (needs Docker)
#
# A key goes with its server: a relay's key needs the relay's address beside it. The script says which
# address it will use before the run, and never prints the key. What it does, said as it goes:
#   1. prepares the checkout, if ./setup.sh has not run yet
#   2. puts the task together: the project's package as it is, and added/ beside it (assemble.sh)
#   3. checks the task with no model: the package's six paths, graded by the package's own verifier
#   4. runs the task, writes the run as a document, and checks the record: with the tool-calling
#      baseline in this checkout; or, with AGENT set to an agent of Harbor's own (hermes, claude-code,
#      ...), through Harbor, which installs that agent in the task's container (docker/harbor-check.sh)
set -euo pipefail

here="$(cd "$(dirname "$0")" && pwd)"
repo="$(cd "$here/../.." && pwd)"
cd "$repo"
task=tasks/offer-start-date
agent="${AGENT:-openai-tools}"
step() { printf '\n== %s\n' "$1"; }

step "1. the checkout"
if [ -x .venv/bin/python ] && [ -d .upstream/runtime ]; then echo "ready"; else ./setup.sh; fi

step "2. the task"
if [ -d "$task" ]; then echo "$task is there already"; else "$here/assemble.sh"; fi

step "3. the task checked, with no model"
runner/pale-run check "$task" --all | tail -n 14

if [ -z "${OPENAI_API_KEY:-}" ] || [ -z "${MODEL:-}" ]; then
  printf '\nThe part that needs no model is done. For a run with %s, name a key, its server and a model:\n' "$agent"
  printf '    export OPENAI_API_KEY=...\n'
  printf '    export OPENAI_BASE_URL=https://your-server/v1   # a relay or a server of your own; leave it out for OpenAI itself\n'
  printf '    MODEL=<model> %s\n' "demo/offer-start-date/run.sh"
  exit 0
fi

if [ -n "${OPENAI_BASE_URL:-}" ]; then server="$OPENAI_BASE_URL (OPENAI_BASE_URL)"
else server="OpenAI's own, since OPENAI_BASE_URL is not set"; fi

if [ "$agent" != openai-tools ]; then
  step "4. the run through Harbor: Harbor's $agent with $MODEL, the user by the task's rules"
  echo "the model's server: $server; the key: set (OPENAI_API_KEY)"
  command -v docker >/dev/null || { echo "Harbor runs the task in a container: Docker is needed for AGENT=$agent"; exit 1; }
  # Harbor installs the agent in the task's container and starts it; the runner plays the task there.
  TASK="$task" HARBOR_AGENTS="$agent" BASELINE=0 MODEL="$MODEL" exec docker/harbor-check.sh
fi

out="runs/offer-start-date-$agent-$(date +%Y%m%d-%H%M%S)"
mkdir -p runs
step "4. the run: $agent with $MODEL, the user by the task's rules"
echo "the model's server: $server; the key: set (OPENAI_API_KEY)"
status=0
runner/pale-run run "$task" --agent "$agent:$MODEL" --out "$out" > "$out.log" 2>&1 || status=$?
sed -n '/^status:/,$p' "$out.log"
if grep -q "^faults" "$out.log"; then  # why, in the runner's own words: most often the key, the address or the model's name
  printf '\nWhat failed:\n'
  grep -m 1 "the agent failed" "$out.log" | cut -c1-400
fi
runner/pale-run report "$out" --markdown --brief > "$out/report.md"
runner/pale-run report "$out" --html > "$out/replay.html"
runner/pale-run verify "$out" | tail -n 1
printf '\nThe run, to read:      %s/report.md\nThe run, to play:      %s/replay.html\nThe record:            %s\nWhat the runner said:  %s.log\n' "$out" "$out" "$out" "$out"
exit "$status"
