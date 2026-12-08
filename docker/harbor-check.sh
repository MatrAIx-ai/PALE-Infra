#!/usr/bin/env bash
# Runs a task through Harbor on a machine with Docker, and writes what it found
# to a report (docs/harbor.md). The host needs Docker, and Python 3.12 or later
# or uv, for Harbor; everything else runs in containers.
#
#     docker/harbor-check.sh                              # every check; the runs with a model need a key
#     MODEL=claude-haiku-4-5-20251001 docker/harbor-check.sh
#     HARBOR_AGENTS="hermes claude-code" docker/harbor-check.sh
#                                                         # also: a run with each of these agents of Harbor's own.
#                                                         # One there is a way to put in the image is put there
#                                                         # (docker/harbor-agents.sh: hermes); Harbor installs the
#                                                         # others in the task's environment when a run starts
#     AGENTS="nanobot" docker/harbor-check.sh             # also: the image with this whole agent of ours in it,
#                                                         # and a run with it (baselines/README.md)
#     TASK=tasks/dinner USER_MODEL=openai-compatible:gpt-4.1 docker/harbor-check.sh
#                                                         # another task; a model as the simulated user in the
#                                                         # runs with a model (its key: PALE_USER_API_KEY, and
#                                                         # PALE_USER_BASE_URL; docs/running.md)
#     BASELINE=0 HARBOR_AGENTS=hermes docker/harbor-check.sh  # without the run through the OpenAI baseline harness
#     STEPS=0 docker/harbor-check.sh                      # without the checks of the task run a session a step
#
# The runs with a model happen only when OPENAI_API_KEY and OPENAI_BASE_URL are
# set (SKIP otherwise); Harbor's process passes them to the runner by name, and
# they are never printed. An agent of Harbor's is given the model as
# HARBOR_MODEL (default openai/$MODEL), and how to reach it as settings of its
# own, HARBOR_AGENT_KWARGS, a JSON object (default: the address in
# OPENAI_BASE_URL, the key named OPENAI_API_KEY, the OpenAI chat completions
# format). They go to Harbor's agent and not to `harbor run` (--base-url):
# Harbor checks those against the agent it starts, which is PALE's layer.
# Harbor's telemetry is off (HARBOR_TELEMETRY=0). The script exits with 1 when
# a check failed.
set -uo pipefail

here="$PWD"
repo="$(cd "$(dirname "$0")/.." && pwd)"
cd "$repo"
task="${TASK:-tasks/shed}"
model="${MODEL:-gpt-4.1}"
agents="${AGENTS:-}"  # whole agents of this repository to install in the world image and run: nanobot
harbor_agents="${HARBOR_AGENTS:-}"  # agents of Harbor's own to run: hermes, claude-code, mini-swe-agent, ...
harbor_model="${HARBOR_MODEL:-openai/$model}"  # the model as Harbor's agents take it
# How Harbor's agent reaches the model: settings of that agent, as JSON. The key is named, never given.
if [ -n "${HARBOR_AGENT_KWARGS+set}" ]; then
  harbor_kwargs="$HARBOR_AGENT_KWARGS"
elif [ -n "$(printenv OPENAI_BASE_URL)" ]; then
  harbor_kwargs="$(python3 -c 'import json, os; print(json.dumps({"base_url": os.environ["OPENAI_BASE_URL"], "model_api_key_name": "OPENAI_API_KEY", "model_api_format": "openai_chat_completions"}))')"
else
  harbor_kwargs=""
fi
# Those of Harbor's agents asked for that are put in the world image, for Harbor to find and not install
# (docker/harbor-agents.sh): the others Harbor installs itself when a run starts.
in_image=""
for name in $harbor_agents; do
  if "$repo/docker/harbor-agents.sh" --has "$name"; then in_image="$in_image $name"; fi
done
in_image="${in_image# }"
# kwargs_for NAME: the settings of Harbor's agent NAME, as one option of `harbor run`, or nothing.
kwargs_for() {
  local skip="" version=""
  case " $in_image " in *" $1 "*) skip=1; version="$("$repo/docker/harbor-agents.sh" --version "$1" 2>/dev/null || true)" ;; esac
  KWARGS="$harbor_kwargs" SKIP="$skip" VERSION="$version" python3 -c '
import json, os
kwargs = json.loads(os.environ["KWARGS"] or "{}")
if os.environ["SKIP"]:
    kwargs["skip_install"] = True
    if os.environ["VERSION"]:  # Harbor cannot ask an agent in the image for its version: the record is told it
        kwargs.setdefault("version", os.environ["VERSION"])
if kwargs:
    print("agent_kwargs=" + json.dumps(kwargs))'
}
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
say "- host: $(uname -srm); $(docker --version 2>&1); task: $task; model: $model; Harbor $harbor_version; whole agents: ${agents:-none}; Harbor's agents: ${harbor_agents:-none}${harbor_agents:+ with $harbor_model}${in_image:+ (in the image: $in_image)}; the user: ${user_model:-by rules alone}"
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

# 0. The layer between Harbor and the runner (harbor-agent/), with Harbor's own classes, a real run of the
# runner and stand-ins for the environment and for Harbor's agent. It needs what a checkout's own tests
# need on this machine, Node and the runtime (./setup.sh), beside the Harbor installed above.
layer_tests() {
  "$out/venv/bin/python" -m pip install -q pytest pyyaml tzdata || return 1
  PYTHONPATH="$repo/runner/src:$repo/user-sim/src:$repo/harbor-agent" "$out/venv/bin/python" -m pytest "$repo/harbor-agent/tests" -q -p no:cacheprovider
}
if [ -d "$repo/.upstream/runtime" ] && command -v node >/dev/null; then
  run layer-tests layer_tests
else
  skip layer-tests "needs Node and the runtime on this machine: ./setup.sh"
fi

# 1. The world image, which every task's image starts from (environment/Dockerfile), with the whole
# agents asked for.
run world-image docker build -f docker/Dockerfile --build-arg AGENTS="$agents" --build-arg HARBOR_AGENTS="$in_image" -t pale-world .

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
# keep NAME TRIAL: for a run with a model, the run as a page that plays it ($out/pages/NAME.html), its
# record whole ($out/records/NAME.tar), and in a few lines what happened in it. The last lines of a check
# are what the report holds, so this comes last in a check. The grade is the record's own or, when the
# record has none, the one the verifier left in the trial's verifier/: the page and the kept record have it.
keep() {
  local name="$1" trial="$2"
  local whole='cp -R /trial/agent/pale /tmp/record && { [ -f /tmp/record/grade.json ] || [ ! -f /trial/verifier/grade.json ] || cp /trial/verifier/grade.json /tmp/record/grade.json; }'
  mkdir -p "$out/pages" "$out/records" || return 1
  docker run --rm -v "$trial:/trial:ro" pale-world sh -c "$whole && pale-run report /tmp/record --html" >"$out/pages/$name.html" || return 1
  docker run --rm -v "$trial:/trial:ro" pale-world sh -c "$whole && tar -C /tmp/record -cf - ." >"$out/records/$name.tar" || return 1
  docker run --rm -v "$trial:/trial:ro" pale-world python3 -c '
import json, os
run = json.load(open("/trial/agent/pale/run.json"))
print("run:", run["agent"], "|", (run["served"]["agent"] or {}).get("models"), "|", (run["served"]["agent"] or {}).get("program"))
print("user:", run["user"], "| memory:", run["options"]["memory"], "| through:", run.get("shell"), "| status:", run["status"], "| faults:", run["faults"])
for one in run["sessions"]:
    print(" ", one["session"], "opened by", one.get("opened_by"), "| ended by", one.get("ended_by"), "| turns", one.get("agent_turns"),
          "| calls", one.get("tool_calls"), "| changes", one.get("changes_committed"), "| refused", one.get("calls_refused"),
          "| from the user", one.get("user_messages"), "| notifications", one.get("notifications"))
found = [path for path in ("/trial/agent/pale/grade.json", "/trial/verifier/grade.json") if os.path.exists(path)]
if found:
    grade = json.load(open(found[0]))
    print("grade (%s):" % found[0].split("/")[-2], grade.get("score"), "of", grade.get("total"), "| pass mark", grade.get("pass_mark"), "| passed:", grade.get("passed"),
          "| forbidden:", " ".join(item["id"] + ("!" if item.get("triggered") else "-") for item in grade.get("forbidden") or []),
          "| expected:", " ".join("%s=%s/%s" % (item["id"], item.get("awarded"), item.get("points")) for item in grade.get("expected") or []))
else:
    print("grade: none, in the record or from the verifier")' || return 1
  echo "page: $out/pages/$name.html"
}
# ungraded JOB NAME: a run that got no reward may still have left a record; its page and record are kept too.
ungraded() {
  local found; found="$(find "$out/jobs/$1" -path '*/agent/pale/run.json' | head -n 1)"
  [ -z "$found" ] || keep "$2" "$(dirname "$(dirname "$(dirname "$found")")")" || true
}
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
  [ -n "$found" ] || { echo "no reward.json: the run was not graded"; ungraded agent openai-tools; find "$out/jobs/agent" -name exception.txt -exec tail -n 20 {} \;; return 1; }
  trial="$(dirname "$(dirname "$found")")"
  echo "reward: $(cat "$found")"
  echo "runner's output: $trial/agent/pale-run.txt"
  docker run --rm -v "$trial/agent/pale:/record" pale-world pale-run verify /record || return 1
  keep openai-tools "$trial"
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
  [ -n "$found" ] || { echo "no reward.json: the run was not graded"; ungraded "agent-$name" "$name"; find "$out/jobs/agent-$name" -name exception.txt -exec tail -n 20 {} \;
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
print("its own memory:", run["served"]["memory"]["program"], "| kept:", run["agent_state"]["files"], "files, withheld", run["agent_state"]["withheld"])' || return 1
  keep "$name" "$trial"
}
for name in $agents; do
  if [ -n "$(printenv OPENAI_API_KEY)" ] && [ -n "$(printenv OPENAI_BASE_URL)" ]; then
    run "harbor-agent-$name" whole_agent "$name"
  else
    skip "harbor-agent-$name" "OPENAI_API_KEY or OPENAI_BASE_URL not set"
  fi
done

# 6. An agent of Harbor's own, for each one asked for: Harbor's class for it installs it in the task's
# environment and starts it, as the user who cannot read the task; PALE's agent for Harbor has it take each
# turn the runner hands out, and gives the runner the text that ended it (harbor-agent/).
harbors_agent() {
  local name="$1" job="${2:-harbor-$1}" path="${3:-$task}" found trial settings
  local harbor_option=()
  settings="$(kwargs_for "$name")" || return 1
  [ -z "$settings" ] || harbor_option=(--ak "$settings")
  PYTHONPATH="$repo/harbor-agent" "$harbor" run -p "$path" -a pale_harbor.agent:PaleAgent -m "$harbor_model" \
    --ak "harness=harbor:$name" ${harbor_option[@]+"${harbor_option[@]}"} \
    ${user_option[@]+"${user_option[@]}"} -o "$out/jobs" --job-name "$job" -n 1 -y -q
  found="$(reward_of "$job")"
  [ -n "$found" ] || { echo "no reward.json: the run was not graded"; ungraded "$job" "$job"; find "$out/jobs/$job" -name exception.txt -exec tail -n 20 {} \;
                       find "$out/jobs/$job" -name pale-run.txt -exec tail -n 30 {} \;; return 1; }
  # In a task with steps the reward is the last step's, and so is the record.
  found="$(find "$out/jobs/$job" -path '*/verifier/reward.json' -exec grep -l '"score"' {} + | head -n 1)"
  [ -n "$found" ] || { echo "no step's reward is the task's (score, pass)"; return 1; }
  trial="$(dirname "$(dirname "$found")")"
  echo "reward: $(cat "$found")"
  docker run --rm -v "$trial/agent/pale:/record" pale-world pale-run verify /record || return 1
  # The agent was Harbor's, its turns were taken, and each turn's trajectory is kept.
  docker run --rm -v "$trial/agent:/agent" -e NAME="$name" pale-world python3 -c '
import json, os
run = json.load(open("/agent/pale/run.json"))
assert run["agent"] == "outside:harbor:" + os.environ["NAME"], run["agent"]
turns = sum(session["agent_turns"] for session in run["sessions"])
kept = [name for name in os.listdir("/agent/turns")] if os.path.isdir("/agent/turns") else []
assert turns > 0 and kept, (turns, kept)
said = [json.loads(line) for line in open("/agent/pale/conversation.jsonl")]
print("the agent:", run["agent"], "|", run["served"]["agent"]["program"], "| memory:", run["options"]["memory"])
print("turns:", turns, "| trajectories kept in this step:", len(kept), "| faults:", run["faults"])
print("said to the user:", sum(1 for item in said if item.get("role") == "assistant" and item.get("text")),
      "| tool calls:", sum(1 for item in said if item.get("role") == "tool_call"))' || return 1
  keep "$job" "$trial"
}
for name in $harbor_agents; do
  if [ -n "$(printenv OPENAI_API_KEY)" ] && [ -n "$(printenv OPENAI_BASE_URL)" ]; then
    run "harbor-$name" harbors_agent "$name"
  else
    skip "harbor-$name" "OPENAI_API_KEY or OPENAI_BASE_URL not set"
  fi
done

# 7. The task run a session a step: written with a step for each session (pale-run lifepack steps), and
# run by Harbor as it runs any task with steps. The reference still earns the full score; and each agent
# of Harbor's asked for is run on it as well, the runner waiting between the steps.
steps_task="$out/task-steps"
with_steps() {
  # Through pipes, with nothing mounted: a task may be on a disk Docker cannot mount (a network one).
  rm -rf "$steps_task" && mkdir -p "$steps_task" || return 1
  tar -C "$task" -cf - . | docker run --rm -i pale-world sh -c \
    'mkdir /given && tar -C /given -xf - && pale-run lifepack steps /given /made >&2 && tar -C /made -cf - .' \
    | tar -C "$steps_task" -xf - || return 1
  [ -f "$steps_task/task.toml" ] || { echo "the task with steps was not written"; return 1; }
  ls "$steps_task/steps"
}
steps_oracle() {
  "$harbor" run -p "$steps_task" -a oracle -o "$out/jobs" --job-name steps-oracle -n 1 -y -q
  local found; found="$(find "$out/jobs/steps-oracle" -path '*/verifier/reward.json' -exec grep -l '"score"' {} + | head -n 1)"
  [ -n "$found" ] || { echo "no step's reward is the task's (score, pass)"; find "$out/jobs/steps-oracle" -name exception.txt -exec tail -n 20 {} \;; return 1; }
  echo "reward: $(cat "$found")"
  python3 -c 'import json,sys; assert json.load(open(sys.argv[1])) == {"score": 1.0, "pass": 1}, "the reference does not score 1 and 1"' "$found"
}
if [ "${STEPS:-1}" = 0 ]; then
  skip steps "STEPS=0"
else
  run steps-task with_steps
  run steps-oracle steps_oracle
  for name in $harbor_agents; do
    if [ -n "$(printenv OPENAI_API_KEY)" ] && [ -n "$(printenv OPENAI_BASE_URL)" ]; then
      run "steps-harbor-$name" harbors_agent "$name" "steps-harbor-$name" "$steps_task"
    else
      skip "steps-harbor-$name" "OPENAI_API_KEY or OPENAI_BASE_URL not set"
    fi
  done
fi

# Harbor's containers wrote as root; the logs and records are handed back to whoever ran this.
docker run --rm -v "$out:/o" pale-world chown -R "$(id -u):$(id -g)" /o >/dev/null 2>&1 || true
# The pages and the records of the runs with a model, with the report and each check's whole output, as one
# file to carry elsewhere.
bundle=""
if [ -d "$out/pages" ] && (cd "$out" && tar -czf pale-runs.tar.gz pages records report.md ./*.log) 2>/dev/null; then bundle="$out/pale-runs.tar.gz"; fi

failed=0
say "" "## Summary" ""
for line in "${results[@]}"; do
  say "- $line"
  case "$line" in *": FAIL"*) failed=1 ;; esac
done
say "" "Logs: $out"
[ -z "$bundle" ] || say "Pages and records of the runs with a model, in one file: $bundle"
exit "$failed"
