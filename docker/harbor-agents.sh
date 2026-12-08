#!/bin/sh
# Run while the world image is built, with the agents of Harbor's own to put in it
# (docker/Dockerfile, HARBOR_AGENTS; docs/harbor.md):
#
#     docker build -f docker/Dockerfile --build-arg HARBOR_AGENTS="hermes" -t pale-world .
#     docker/harbor-agents.sh --has NAME      # is there a way to put NAME in the image? (exit 0 or 1)
#     docker/harbor-agents.sh --version NAME  # the version of NAME it puts there
#
# Harbor installs its agents itself when a run starts. An agent is put in the
# image instead, and Harbor told to skip its install (`skip_install`), when
# that is the better way: the version is then one this file names, a run does
# not wait for an install or need the network for it, and an install Harbor
# cannot finish is not in the way. Hermes Agent is such a case: after its
# installer Harbor 0.27.0 runs `hermes version`, a command Hermes has not had
# since August 2026, so the install Harbor does itself always fails.
#
# An agent is installed by its project's own installer, as the user it will
# run as in a task's image (pale-agent, docker/harbor-task.sh) and in that
# user's home, where Harbor's class for the agent looks for it. Nothing of the
# runner, the task or the system becomes that user's.
set -eu
user=pale-agent
uid=1500
# Hermes Agent: its release v0.23.5, by its commit, with its own installer of that commit. Without the
# browser and the computer-use driver, which a task has no use for and which want libraries of a desktop.
hermes_commit=a428f5344f777ccafe389c79d5b09384abef1437
hermes_version=v0.23.5

if [ "${1:-}" = --has ]; then
  case "${2:-}" in hermes) exit 0 ;; *) exit 1 ;; esac
fi
if [ "${1:-}" = --version ]; then  # the version this file puts in the image, for a run's record
  case "${2:-}" in hermes) echo "$hermes_version"; exit 0 ;; *) exit 1 ;; esac
fi
[ "$#" -gt 0 ] || exit 0
# The same user harbor-task.sh makes; whichever comes first makes it.
id "$user" >/dev/null 2>&1 || useradd --uid "$uid" --user-group --create-home --shell /usr/sbin/nologin "$user"
[ "$(id -u "$user")" = "$uid" ] || { echo "$user is not uid $uid" >&2; exit 1; }
command -v setpriv >/dev/null || { echo "setpriv is missing (util-linux)" >&2; exit 1; }
as_agent() { setpriv --reuid="$uid" --regid="$uid" --clear-groups -- env HOME="/home/$user" USER="$user" "$@"; }

for name in "$@"; do
  case "$name" in
    hermes)
      as_agent bash -c "set -euo pipefail
        curl -fsSL https://raw.githubusercontent.com/NousResearch/hermes-agent/$hermes_commit/scripts/install.sh \
          | bash -s -- --skip-setup --skip-browser --skip-computer-use --commit $hermes_commit"
      # Where Harbor's class for Hermes looks for it, and that it starts.
      as_agent bash -c 'export PATH="$HOME/.local/bin:$PATH"; command -v hermes >/dev/null && hermes --help >/dev/null' \
        || { echo "hermes was installed and does not start as $user" >&2; exit 1; }
      echo "Hermes Agent at $(printf '%s' "$hermes_commit" | cut -c1-10) is in /home/$user"
      ;;
    *) echo "no way to put Harbor's agent '$name' in the image is written here (docker/harbor-agents.sh)" >&2; exit 1 ;;
  esac
done
