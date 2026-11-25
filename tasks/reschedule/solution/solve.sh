#!/usr/bin/env bash
# The reference solution: solution/reference.yaml replayed through the tools
# the agent has, then graded. Needs PALE-Infra's pale-run and the runtime named
# in the package's manifest.json. PALE_OUT is where the record is written.
set -euo pipefail
task="$(cd "$(dirname "$0")/.." && pwd)"
exec pale-run replay "$task" --approach "${1:-reference}" --out "${PALE_OUT:-/logs/agent/reference}"
