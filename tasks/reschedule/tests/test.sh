#!/usr/bin/env bash
# Grades the run in PALE_RUN_DIR against tests/rubrics.yaml and writes
# Harbor's reward: reward.json with `score` (the rubric score from 0 to 1)
# and `pass` (1 when the whole task is passed, else 0), and grade.json with
# every item. A run that cannot be graded (it did not complete, or its record
# does not agree with Core's audit) gets no reward: that is a failure of the
# equipment, not a score of the agent. Items a judge decides need PALE_JUDGE
# (PROVIDER:MODEL) and its key; without them such a run is not graded.
set -euo pipefail
task="${PALE_TASK:-$(cd "$(dirname "$0")/.." && pwd)}"
run="${PALE_RUN_DIR:?set PALE_RUN_DIR to the directory of the run to grade}"
out="${PALE_VERIFIER_DIR:-/logs/verifier}"
mkdir -p "$out"
pale-run grade "$run" --task "$task" --reward "$out/reward.json" ${PALE_JUDGE:+--judge "$PALE_JUDGE"}
cp "$run/grade.json" "$out/grade.json"
