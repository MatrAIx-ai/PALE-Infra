#!/usr/bin/env bash
# The reference solution: solution/reference.yaml replayed through the tools
# the agent has (graded when tests/ is there). Needs PALE-Infra's pale-run and
# the runtime named in the package's manifest.json. PALE_TASK is the task (in
# Harbor, /task; task.toml, [solution.env]) and PALE_OUT where the record is
# written.
set -euo pipefail
task="${PALE_TASK:-$(cd "$(dirname "$0")/.." && pwd)}"
exec pale-run replay "$task" --approach "${1:-reference}" --out "${PALE_OUT:-/logs/agent/pale}"
