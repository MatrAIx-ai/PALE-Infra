#!/bin/sh
# Prepares a checkout of this repository:
#   1. checks Python (3.10 or later) and Node.js (18 or later);
#   2. makes the Python environment in .venv if it is not there;
#   3. fetches the public runtime at the commit named in
#      runner/runtime.lock.json into .upstream/runtime (and an older one,
#      for one test, into .upstream/older);
#   4. loads the sample tasks that have App data into the real Apps as a check.
# It can be run again at any time. It changes nothing outside this repository.
set -eu
root="$(cd "$(dirname "$0")" && pwd)"
say() { printf '%s\n' "$*"; }
fail() { printf 'setup: %s\n' "$*" >&2; exit 1; }

# -- Node --------------------------------------------------------------------
node="${PALE_NODE:-}"
if [ -z "$node" ]; then
  for candidate in "$(command -v node 2>/dev/null || true)" /opt/homebrew/opt/node@22/bin/node /opt/homebrew/bin/node /usr/local/bin/node; do
    if [ -n "$candidate" ] && [ -x "$candidate" ]; then node="$candidate"; break; fi
  done
fi
[ -n "$node" ] && [ -x "$node" ] || fail "Node.js was not found. Install Node 18 or later, or set PALE_NODE to the node binary."
major="$("$node" -p 'process.versions.node.split(".")[0]')"
[ "$major" -ge 18 ] || fail "$node is Node $major; the public runtime needs 18 or later."
say "node:    $node ($("$node" --version))"

# -- Python --------------------------------------------------------------------
venv="$root/.venv"
if [ ! -x "$venv/bin/python" ]; then
  python="${PALE_PYTHON:-python3}"
  "$python" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' \
    || fail "$python is older than Python 3.10. Set PALE_PYTHON to a newer one."
  say "python:  making $venv"
  # When this fails (Debian and Ubuntu without python3-venv), it leaves an environment
  # without pip, which the next run would take for a whole one.
  "$python" -m venv "$venv" || {
    rm -rf "$venv"
    fail "$python could not make $venv. On Debian or Ubuntu, install the package python3-venv and run this again."
  }
fi
"$venv/bin/python" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' \
  || fail "$venv uses a Python older than 3.10. Remove it and run this again."
# tzdata: the IANA time zones, for a system without them (slim container images).
if ! "$venv/bin/python" -c 'import yaml, pytest, tzdata' 2>/dev/null; then
  "$venv/bin/python" -m pip --version >/dev/null 2>&1 || fail "$venv has no pip. Remove it and run this again."
  "$venv/bin/python" -m pip install --quiet "pyyaml>=6" "pytest>=8" "tzdata" "tomli>=2; python_version < '3.11'"
fi
say "python:  $venv/bin/python ($("$venv/bin/python" --version 2>&1))"

# -- the public runtime, at the pinned commit -----------------------------------
read_lock() { "$venv/bin/python" -c 'import json,sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])' "$root/runner/runtime.lock.json" "$1"; }
repository="$(read_lock repository)"
# checkout FOLDER COMMIT: the public repository at COMMIT in FOLDER, fetched only if it is not there.
checkout() {
  if [ "$(git -C "$1" rev-parse HEAD 2>/dev/null || true)" != "$2" ]; then
    say "runtime: fetching $2"
    mkdir -p "$1"
    [ -d "$1/.git" ] || git -C "$1" init --quiet
    git -C "$1" fetch --quiet --depth 1 "$repository" "$2" || fail "could not fetch $2 from $repository"
    git -C "$1" -c advice.detachedHead=false checkout --quiet --force FETCH_HEAD
  fi
  [ "$(git -C "$1" rev-parse HEAD)" = "$2" ] || fail "$1 is not at $2"
}
commit="$(read_lock commit)"
runtime="$root/.upstream/runtime"
checkout "$runtime" "$commit"
say "runtime: $runtime at $(printf '%s' "$commit" | cut -c1-7) (runtime $(read_lock runtime_version))"
# An older runtime, for one test only (runtime.lock.json, older_note).
checkout "$root/.upstream/older" "$(read_lock older_commit)"
say "runtime: $root/.upstream/older at $(read_lock older_commit | cut -c1-7), for the tests"

# -- a check on the real Apps -----------------------------------------------------
for task in "$root"/tasks/*/; do
  PALE_NODE="$node" PALE_RUNTIME="$runtime" "$root/runner/pale-run" check "$task" >/dev/null \
    || fail "the sample task $task does not load; run: runner/pale-run check $task"
  say "check:   $(basename "$task") loads and its timeline can be walked"
done
say "Ready. Run the tests with:  (cd user-sim && ../.venv/bin/python -m pytest -q) && (cd runner && ../.venv/bin/python -m pytest -q)"
