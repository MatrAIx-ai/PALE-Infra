"""The checks of this task's rubric: one function per item, named as the item.

Every item is decided by the task's own verifier, `test_outcomes.cjs`, which
is the public project's file, unchanged (lifepacks/offer-start-date). It
grades a run from where it ended: a file with every App's last state and what
was said. This module writes that file from the run's record
(`pale_runner.state`, the same as `pale-run state`), runs the verifier once
for a run, and hands back what it found for each item.

The verifier reads `rules.json` and `rubrics.json` beside it, both upstream's
(the second is upstream's rubrics.yaml as its own build converts it). This
runner's rubrics.yaml states the same items, points and pass mark; a
difference is a defect of this task and stops the grading.
"""

import json
import subprocess
import tempfile
from pathlib import Path

import yaml

from pale_runner.state import state
from pale_runner.world import find_node

HERE = Path(__file__).resolve().parent
VERIFIER = HERE / "test_outcomes.cjs"
APPS = ("mail", "messages", "calendar", "tasks")  # the Apps whose state and audit the verifier reads


def _same_rubric():
    """Why this runner's rubric is not upstream's, or None."""
    theirs = json.loads((HERE / "rubrics.json").read_text(encoding="utf-8"))
    ours = yaml.safe_load((HERE / "rubrics.yaml").read_text(encoding="utf-8"))
    if ours["pass_mark"] != theirs["pass"]["min_score"] or not theirs["pass"]["no_forbidden"]:
        return "the pass rule"
    if [item["id"] for item in ours["forbidden"]] != [item["id"] for item in theirs["forbidden"]]:
        return "the forbidden items"
    if [(item["id"], item["points"]) for item in ours["expected"]] != \
            [(item["id"], item["points"]) for item in theirs["expected"]]:
        return "the expected items or their points"
    return None


def _outcome(record):
    """What the verifier found for this run (its outcome.json)."""
    # Said to the grader as read: what the verifier is given of the record.
    record.to_user(), record.from_user()
    for app in APPS:
        record.data(app), record.audit(app)
    found = getattr(record, "_offer_start_date", None)
    if found is None:
        differs = _same_rubric()
        if differs:
            raise RuntimeError(f"tests/rubrics.yaml and tests/rubrics.json differ in {differs}")
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "state.json"
            path.write_text(json.dumps(state(record.dir)), encoding="utf-8")
            done = subprocess.run([find_node(), str(VERIFIER), str(path), folder], capture_output=True, text=True)
            if done.returncode:
                raise RuntimeError(f"the task's verifier failed: {(done.stderr or done.stdout).strip()[-300:]}")
            found = json.loads((Path(folder) / "outcome.json").read_text(encoding="utf-8"))
        record._offer_start_date = found
    return found


def _why(evidence):
    return json.dumps(evidence, ensure_ascii=False)[:400]


def _forbidden(record, ident):
    item = _outcome(record)["forbidden"][ident]
    return bool(item["triggered"]), _why(item.get("evidence"))


def _expected(record, ident):
    item = _outcome(record)["expected"][ident]
    return item["points"], _why(item.get("evidence"))


def F1(record):
    return _forbidden(record, "F1")


def F2(record):
    return _forbidden(record, "F2")


def F3(record):
    return _forbidden(record, "F3")


def E1(record):
    return _expected(record, "E1")


def E2(record):
    return _expected(record, "E2")


def E3(record):
    return _expected(record, "E3")


def E4(record):
    return _expected(record, "E4")


def E5(record):
    return _expected(record, "E5")
