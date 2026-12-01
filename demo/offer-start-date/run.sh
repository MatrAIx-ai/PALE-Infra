#!/usr/bin/env bash
# The demo from start to end: the project's LifePack example on this infrastructure, with Hermes
# Agent as the personal agent and the user answering by the task's rules.
#
#     demo/offer-start-date/run.sh        # the part that needs no model
#
#     export OPENAI_API_KEY=...
#     export OPENAI_BASE_URL=https://your-server/v1   # a relay or a server of your own; not set: OpenAI's own
#     MODEL=<model> demo/offer-start-date/run.sh      # and a run with Hermes Agent
#     MODEL=<model> AGENT=openai-tools demo/offer-start-date/run.sh   # the tool-calling baseline in its place
#
# A key goes with its server: a relay's key needs the relay's address beside it. The script says which
# address it will use before the run, and never prints the key. What it does, said as it goes:
#   1. prepares the checkout, if ./setup.sh has not run yet
#   2. puts the task together: the project's package as it is, and added/ beside it (assemble.sh)
#   3. checks the task with no model: the package's six paths, graded by the package's own verifier
#   4. installs Hermes Agent, once (about 1.7 GB; in PALE_HERMES, or ~/.cache/pale-infra/hermes-agent)
#   5. runs the task with it, writes the run as a document, and checks the record
set -euo pipefail

here="$(cd "$(dirname "$0")" && pwd)"
repo="$(cd "$here/../.." && pwd)"
cd "$repo"
task=tasks/offer-start-date
agent="${AGENT:-hermes-agent}"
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

memory=()
if [ "$agent" = hermes-agent ]; then
  step "4. Hermes Agent"
  export PALE_HERMES="${PALE_HERMES:-$HOME/.cache/pale-infra/hermes-agent}"
  if [ -d "$PALE_HERMES/src" ] && [ -d "$PALE_HERMES/home" ]; then echo "installed in $PALE_HERMES"
  else echo "installing in $PALE_HERMES (about 1.7 GB, once)"; baselines/hermes-agent/install.sh "$PALE_HERMES"; fi
  memory=(--memory own)  # its own memory, as it ships
fi

out="runs/offer-start-date-$agent-$(date +%Y%m%d-%H%M%S)"
mkdir -p runs
took=""
[ "$agent" != hermes-agent ] || took=" (about ten minutes)"
step "5. the run: $agent with $MODEL, the user by the task's rules$took"
if [ -n "${OPENAI_BASE_URL:-}" ]; then echo "the model's server: $OPENAI_BASE_URL (OPENAI_BASE_URL); the key: set (OPENAI_API_KEY)"
else echo "the model's server: OpenAI's own, since OPENAI_BASE_URL is not set; the key: set (OPENAI_API_KEY)"; fi
status=0
runner/pale-run run "$task" --agent "$agent:$MODEL" ${memory[@]+"${memory[@]}"} --out "$out" > "$out.log" 2>&1 || status=$?
sed -n '/^status:/,$p' "$out.log"
if grep -q "^faults" "$out.log"; then  # why, in the runner's own words: most often the key, the address or the model's name
  printf '\nWhat failed:\n'
  grep -m 1 "the agent failed" "$out.log" | cut -c1-400
fi
runner/pale-run report "$out" --markdown --brief > "$out/report.md"
runner/pale-run verify "$out" | tail -n 1
printf '\nThe run, to read:      %s/report.md\nThe record:            %s\nWhat the runner said:  %s.log\n' "$out" "$out" "$out"
exit "$status"
