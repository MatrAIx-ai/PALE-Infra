#!/bin/sh
# Run while a task's image is built (the task's environment/Dockerfile, which
# copies the task to TASK first). Afterwards:
#   - the task is root's alone: the runner reads it, the agent's harness cannot;
#   - tests/ and solution/ in it point to /tests and /solution, where Harbor
#     brings them for the verifier and the oracle;
#   - the harness has a user of its own, pale-agent (uid 1500), which the
#     runner starts it as (harbor-agent/, docs/harbor.md);
#   - what else in the world image would tell about tasks (the samples, the
#     template of `pale-run new`, the tests, the repository's history) is
#     root's alone as well;
#   - the turns' folder is there, enterable by every user.
set -eu
task="${1:?usage: harbor-task.sh TASK}"
uid=1500

id pale-agent >/dev/null 2>&1 || useradd --uid "$uid" --user-group --create-home --shell /usr/sbin/nologin pale-agent
[ "$(id -u pale-agent)" = "$uid" ] || { echo "pale-agent is not uid $uid" >&2; exit 1; }

chown -R root:root "$task"
chmod -R go-rwx "$task"
ln -sfn /tests "$task/tests"
ln -sfn /solution "$task/solution"

for path in /pale/.git /pale/tasks /pale/fixtures /pale/demo /pale/runner/tests /pale/runner/examples \
            /pale/runner/src/pale_runner/template /pale/user-sim/tests /pale/user-sim/examples /pale/baselines/tests; do
  [ ! -e "$path" ] || chmod -R go-rwx "$path"
done

install -d -m 0711 /tmp/pale-turns
command -v setpriv >/dev/null || { echo "setpriv is missing (util-linux)" >&2; exit 1; }
