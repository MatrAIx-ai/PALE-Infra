#!/usr/bin/env bash
# Checks this checkout in containers, on a machine with Docker, and writes what
# it found to a report. The host needs Docker only: everything else runs in the
# world image (docker/Dockerfile) or, for the agent's harness, in python:3.12-slim.
#
#     docker/check.sh                 # every check; the last needs a model key
#     SKIP_TESTS=1 docker/check.sh    # without the two test suites (they take most of the time)
#     MODEL=gpt-4.1 docker/check.sh   # the model of the harness check (default gpt-4.1)
#
# The harness check runs only when OPENAI_API_KEY and OPENAI_BASE_URL are set in
# the environment (SKIP otherwise); their values are passed by name (-e NAME) and
# never printed. The script exits with 1 when a check failed.
# The checkout's path must not hold spaces (it is mounted into containers).
# What each check does and what passing means: docker/README.md.
set -uo pipefail

here="$PWD"
repo="$(cd "$(dirname "$0")/.." && pwd)"
cd "$repo"
image="${IMAGE:-pale-world}"
model="${MODEL:-gpt-4.1}"
stamp="$(date -u +%Y%m%d-%H%M%S)"
out="${OUT:-$repo/docker-check-$stamp}"  # ignored by git and by the image's build
turns="${TURNS:-/tmp/pale-turns}"  # a turn's folder, mounted at the same path in both containers
# Both absolute, and a relative one taken from where the script was started: docker run -v reads a
# relative path as a volume's name.
out="$(cd "$here" && mkdir -p "$out" && cd "$out" && pwd)" || exit 1
turns="$(cd "$here" && mkdir -p "$turns" && cd "$turns" && pwd)" || exit 1
report="$out/report.md"
results=()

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
inside() { docker run --rm "$@"; }   # a fresh container; the arguments are docker run's, the image among them
# A suite passes when every test passes: a skipped test is one that did not run.
suite='out=$(../.venv/bin/python -m pytest -q -rs 2>&1); code=$?; printf "%s\n" "$out"
  [ "$code" -eq 0 ] || exit "$code"
  if printf "%s\n" "$out" | tail -n 1 | grep -q skipped; then echo "tests were skipped"; exit 1; fi'

say "# Container check of PALE-Infra, $stamp UTC" ""
say "- commit: $(git -C "$repo" rev-parse --short HEAD 2>/dev/null || echo unknown) ($(git -C "$repo" status --porcelain 2>/dev/null | wc -l | tr -d ' ') files changed since)"
say "- host: $(uname -srm); $(docker --version 2>&1); CPUs $(nproc 2>/dev/null || echo ?); free disk $(df -h "$repo" | awk 'NR==2 {print $4}')"
for name in OPENAI_API_KEY OPENAI_BASE_URL; do
  if [ -n "$(printenv "$name")" ]; then say "- $name: set"; else say "- $name: not set (the harness check is left out)"; fi
done

docker info >/dev/null 2>&1 || { say "" "Docker does not answer for this user (docker info failed). Nothing else was tried."; exit 1; }
# Containers write as root to the output and the turns' folder; on a network file
# system that squashes root they cannot, and every check would fail for that alone.
docker pull -q python:3.12-slim >/dev/null
docker run --rm -v "$out:/o" -v "$turns:/t" python:3.12-slim sh -c 'touch /o/.w /t/.w && rm /o/.w /t/.w' >/dev/null 2>&1 || {
  say "" "A container cannot write to $out or $turns (a network file system?). Set OUT= and TURNS= to folders on a local disk. Nothing else was tried."
  exit 1; }

# 1. The image builds from nothing.
run build docker build --no-cache -f docker/Dockerfile -t "$image" .
say "- image: $(docker image inspect -f '{{.Id}} {{.Size}}' "$image" 2>/dev/null | awk '{printf "%s, %.0f MB", $1, $2/1e6}')"

# 2. The tests pass in it, against the real runtime.
if [ -z "${SKIP_TESTS:-}" ]; then
  run tests-user-sim inside "$image" sh -c "cd user-sim && $suite"
  run tests-runner inside -e PALE_REQUIRE_RUNTIME=1 "$image" sh -c "cd runner && $suite"
fi

# 3. The sample tasks load and validate with no network: the world needs none.
run validate-offline inside --network none "$image" sh -c '
  set -e
  for task in shed reschedule dinner flight boiler; do
    pale-run check "tasks/$task"
    pale-run validate "tasks/$task"
  done'

# 4. Harbor's reward: the reference scores 1 and 1, doing nothing 0 and 0.
run reward-offline inside --network none "$image" sh -c '
  set -e
  PALE_OUT=/tmp/ref tasks/shed/solution/solve.sh
  PALE_RUN_DIR=/tmp/ref PALE_VERIFIER_DIR=/tmp/v1 tasks/shed/tests/test.sh
  PALE_OUT=/tmp/none tasks/shed/solution/solve.sh nothing
  PALE_RUN_DIR=/tmp/none PALE_VERIFIER_DIR=/tmp/v0 tasks/shed/tests/test.sh
  echo "reference: $(cat /tmp/v1/reward.json)"; echo "nothing:   $(cat /tmp/v0/reward.json)"
  .venv/bin/python -c "
import json
assert json.load(open(\"/tmp/v1/reward.json\")) == {\"score\": 1.0, \"pass\": 1}, \"the reference does not score 1 and 1\"
assert json.load(open(\"/tmp/v0/reward.json\")) == {\"score\": 0.0, \"pass\": 0}, \"doing nothing does not score 0 and 0\"
print(\"rewards as expected\")"'

# 5. Runs in fresh containers do not leak into each other: three replays at once, the same records.
mkdir -p "$out/replays"
replays() {
  local pids=() name
  for name in a b c; do
    docker run --rm --network none -v "$out/replays:/out" "$image" pale-run replay tasks/shed --out "/out/$name" \
      >"$out/replays/$name.log" 2>&1 & pids+=($!)
  done
  local failed=0
  for pid in "${pids[@]}"; do wait "$pid" || failed=1; done
  [ "$failed" -eq 0 ] || { echo "a replay failed; see replays/*.log"; return 1; }
  docker run --rm --network none -v "$out/replays:/out" "$image" sh -c '
    set -e
    pale-run diff /out/a --against /out/b
    pale-run diff /out/a --against /out/c
    for name in a b c; do said=$(pale-run verify "/out/$name") || exit 1; printf "%s\n" "$said" | tail -n 1; done
    .venv/bin/python -c "
import json
scores = {name: json.load(open(f\"/out/{name}/grade.json\"))[\"score\"] for name in \"abc\"}
print(\"scores:\", scores)
assert len(set(scores.values())) == 1, \"the three replays were graded differently\""' \
    | tee "$out/replays/diff.txt" || return 1
  grep -c "ended with the same records" "$out/replays/diff.txt" | grep -qx 2
}
run replays-isolated replays

# 6. The agent's harness in a container of its own: it reaches the Apps through
# the bridge and cannot read the task. The runner's container has no network;
# it starts the harness's container through the host's daemon. What that
# container is given, the bridge and the harness, is copied out of the checkout
# first, since the daemon may not be able to read it (a home on NFS).
given="$out/given"
mkdir -p "$given"
cp runner/src/pale_runner/bridge.py baselines/openai-tools/harness.py "$given/" && chmod a+r "$given"/*.py
if [ -z "$(printenv OPENAI_API_KEY)" ] || [ -z "$(printenv OPENAI_BASE_URL)" ]; then
  results+=("harness-isolated: SKIP (OPENAI_API_KEY or OPENAI_BASE_URL not set)")
  say "" "### harness-isolated: SKIP (OPENAI_API_KEY or OPENAI_BASE_URL not set)"
else
  harness="docker run -i --rm --init -e PALE_MCP_CONFIG -e OPENAI_API_KEY -e OPENAI_BASE_URL -v $turns:$turns"
  harness="$harness -v $given/bridge.py:/pale-bridge/bridge.py:ro"
  harness="$harness -v $given/harness.py:/h/harness.py:ro python:3.12-slim"
  harness="$harness python3 /h/harness.py --model $model"
  mkdir -p "$out/iso"
  run harness-isolated inside --network none -v /var/run/docker.sock:/var/run/docker.sock \
    -v "$turns:$turns" -v "$out/iso:/out" -e OPENAI_API_KEY -e OPENAI_BASE_URL \
    -e PALE_BRIDGE_COMMAND="python3 /pale-bridge/bridge.py" -e PALE_TURN_DIR="$turns" \
    "$image" sh -c "pale-run run tasks/shed --agent 'exec:$harness' --out /out/run && pale-run verify /out/run"
fi
# What a harness's container is given: the turns' folder and the bridge, nothing of the task.
run harness-cannot-see-the-task docker run --rm -v "$turns:$turns" \
  -v "$given/bridge.py:/pale-bridge/bridge.py:ro" python:3.12-slim sh -c '
    found=$(find / \( -path /proc -o -path /sys \) -prune -o \( -name rubrics.yaml -o -name reference.yaml \
      -o -name test_outcomes.py -o -name script.json -o -name timeline.yaml \) -print 2>/dev/null)
    echo "task files seen: ${found:-none}"; ls /pale 2>&1 | head -n 1; [ -z "$found" ]'

# The containers wrote as root; the logs and records are handed back to whoever ran this.
docker run --rm -v "$out:/o" "$image" chown -R "$(id -u):$(id -g)" /o >/dev/null 2>&1 || true

say "" "## Summary" ""
failed=0
for line in "${results[@]}"; do
  say "- $line"
  case "$line" in *": FAIL"*) failed=1 ;; esac
done
say "" "Logs: $out"
exit "$failed"   # 1 when a check failed; a skipped one does not count
