#!/usr/bin/env bash
# Installs Hermes Agent below this folder, for baselines/hermes-agent/harness.py:
#
#     baselines/hermes-agent/install.sh
#
# Hermes publishes no package that pip can install: its supported ways are its
# own installer, a Docker image and Nix. This runs that installer, from the
# checkout it makes here at the commit named below, one stage at a time, and
# with HOME set to a folder here, so that what the installer writes to a home
# (a command on PATH, a line in the shell's start-up file, Hermes's own home)
# stays in this folder and nothing of the machine is changed. The stages that
# build Hermes's apps, ask for keys or set up its gateway service are left out:
# the harness uses Hermes as a library.
#
# Afterwards: src/ (the checkout, about 0.5 GB) and home/ (Hermes's interpreter
# and dependencies, about 1.2 GB). Neither is kept by git. It needs git, curl
# and the network; Hermes's installer fetches its own Python.
set -eu
here="$(cd "$(dirname "$0")" && pwd)"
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
ls "$here"/home/.hermes/tools/python-*/bin/python3 >/dev/null
echo "Hermes Agent at $(printf '%s' "$commit" | cut -c1-7) is in $here"
