#!/usr/bin/env bash
# Installs Hermes Agent for baselines/hermes-agent/harness.py, below this
# folder or the one given:
#
#     baselines/hermes-agent/install.sh [FOLDER]
#
# Hermes keeps locks in what it installed, so whoever runs it must be able to
# write there: install it as the user who will run it. With another FOLDER, the
# harness is told of it by PALE_HERMES (docker/agents.sh does both in an image).
#
# Hermes publishes no package that pip can install: its supported ways are its
# own installer, a Docker image and Nix. This runs that installer, from the
# checkout it makes here at the commit named below, one stage at a time, and
# with HOME set to a folder here, so that what the installer writes to a home
# (a command on PATH, a line in the shell's start-up file, Hermes's own home)
# stays in that folder and nothing of the machine is changed. The stages that
# build Hermes's apps, ask for keys or set up its gateway service are left out:
# the harness uses Hermes as a library.
#
# Afterwards: src/ (the checkout, about 0.5 GB) and home/ (Hermes's interpreter
# and dependencies, about 1.2 GB). Neither is kept by git. It needs git, curl
# and the network; Hermes's installer fetches its own Python.
set -eu
here="${1:-$(cd "$(dirname "$0")" && pwd)}"
mkdir -p "$here"
here="$(cd "$here" && pwd)"
commit=8b1f3640b4f786006e4e314a72a56774e3324367
repository=https://github.com/NousResearch/hermes-agent

if [ "$(git -C "$here/src" rev-parse HEAD 2>/dev/null || true)" != "$commit" ]; then
  mkdir -p "$here/src"
  [ -d "$here/src/.git" ] || git -C "$here/src" init --quiet
  git -C "$here/src" fetch --quiet --depth 1 "$repository" "$commit"
  git -C "$here/src" -c advice.detachedHead=false checkout --quiet --force FETCH_HEAD
fi
mkdir -p "$here/home"
for stage in prerequisites venv python-deps; do
  HOME="$here/home" bash "$here/src/scripts/install.sh" --stage "$stage" --non-interactive --skip-browser \
    --skip-computer-use --channel main --commit "$commit" --hermes-home "$here/home/.hermes" --dir "$here/src"
done
python="$(ls "$here"/home/.hermes/tools/python-*/bin/python3 2>/dev/null | tail -n 1)"
[ -x "$python" ] || { echo "hermes-agent: its installer left no Python in $here/home/.hermes/tools" >&2; exit 1; }
# Compiled once, so that a start does not compile the checkout again.
"$python" -I -m compileall -q "$here/src" >/dev/null 2>&1 || true
echo "Hermes Agent at $(printf '%s' "$commit" | cut -c1-7) is in $here"
