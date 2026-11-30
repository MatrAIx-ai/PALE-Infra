#!/bin/sh
# Run while the world image is built, with the whole agents to install in it
# (docker/Dockerfile, AGENTS; baselines/README.md):
#
#     docker build -f docker/Dockerfile --build-arg AGENTS="nanobot hermes-agent" -t pale-world .
#
# An agent is installed by its own baselines/<name>/install.sh, as the user the
# harness runs as in a task's image (pale-agent, docker/harbor-task.sh) and in
# that user's home, /home/pale-agent/agents/<name>: an agent is that user's own
# program, and one of them (Hermes) must be able to write where it is installed.
# Nothing of the runner, the task or the system becomes that user's.
set -eu
user=pale-agent
uid=1500
[ "$#" -gt 0 ] || exit 0
# The same user harbor-task.sh makes; whichever comes first makes it.
id "$user" >/dev/null 2>&1 || useradd --uid "$uid" --user-group --create-home --shell /usr/sbin/nologin "$user"
[ "$(id -u "$user")" = "$uid" ] || { echo "$user is not uid $uid" >&2; exit 1; }
command -v setpriv >/dev/null || { echo "setpriv is missing (util-linux)" >&2; exit 1; }
# What the agents' installers need of the system and the image has not: curl, which Hermes's installer
# asks for (git is there), and libatomic, which the Node that installer fetches is linked against.
apt-get update && apt-get install -y --no-install-recommends curl libatomic1 && rm -rf /var/lib/apt/lists/*
install -d -o "$user" -g "$user" "/home/$user/agents"
for name in "$@"; do
  script="/pale/baselines/$name/install.sh"
  [ -x "$script" ] || { echo "no whole agent named $name (baselines/$name/install.sh)" >&2; exit 1; }
  install -d -o "$user" -g "$user" "/home/$user/agents/$name"
  setpriv --reuid="$uid" --regid="$uid" --clear-groups -- env HOME="/home/$user" "$script" "/home/$user/agents/$name"
done
