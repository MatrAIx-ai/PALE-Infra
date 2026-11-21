#!/bin/sh
# Prepares a checkout of this repository:
#   1. checks Python (3.10 or later) and Node.js (18 or later);
#   2. makes the Python environment in .venv if it is not there;
#   3. fetches the public runtime at the commit named in
#      runner/runtime.lock.json into .upstream/runtime;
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
  "$python" -m venv "$venv"
fi
"$venv/bin/python" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' \
  || fail "$venv uses a Python older than 3.10. Remove it and run this again."
"$venv/bin/python" -c 'import yaml, pytest' 2>/dev/null \
  || "$venv/bin/python" -m pip install --quiet "pyyaml>=6" "pytest>=8" "tomli>=2; python_version < '3.11'"
say "python:  $venv/bin/python ($("$venv/bin/python" --version 2>&1))"

# -- the public runtime, at the pinned commit -----------------------------------
read_lock() { "$venv/bin/python" -c 'import json,sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])' "$root/runner/runtime.lock.json" "$1"; }
repository="$(read_lock repository)"
commit="$(read_lock commit)"
runtime="$root/.upstream/runtime"
if [ "$(git -C "$runtime" rev-parse HEAD 2>/dev/null || true)" != "$commit" ]; then
  say "runtime: fetching $commit"
  mkdir -p "$runtime"
  [ -d "$runtime/.git" ] || git -C "$runtime" init --quiet
  git -C "$runtime" fetch --quiet --depth 1 "$repository" "$commit" \
    || fail "could not fetch $commit from $repository"
  git -C "$runtime" -c advice.detachedHead=false checkout --quiet --force FETCH_HEAD
fi
[ "$(git -C "$runtime" rev-parse HEAD)" = "$commit" ] || fail "$runtime is not at $commit"
say "runtime: $runtime at $(printf '%s' "$commit" | cut -c1-7) (runtime $(read_lock runtime_version))"

# -- a check on the real Apps -----------------------------------------------------
for task in "$root"/tasks/*/; do
  # A task with only the user's side has nothing to load into the Apps.
  [ -d "$task/context/apps" ] || continue
  PALE_NODE="$node" PALE_RUNTIME="$runtime" "$root/runner/pale-run" check "$task" >/dev/null \
    || fail "the sample task $task does not load; run: runner/pale-run check $task"
  say "check:   $(basename "$task") loads and its timeline can be walked"
done
say "Ready. Run the tests with:  (cd user-sim && ../.venv/bin/python -m pytest -q) && (cd runner && ../.venv/bin/python -m pytest -q)"
