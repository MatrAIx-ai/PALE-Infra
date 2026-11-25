"""How often the judge agrees with people (agreement.py). No runtime, no model."""

from __future__ import annotations

import csv
import json

import pytest

from pale_runner.agreement import SheetError, agreement, render, sheet
from pale_runner.cli import main


def graded(root, name, answers):
    run = root / name
    run.mkdir(parents=True)
    questions = [{"item": item, "question": f"Q{i}?", "material": f"text {i}\nsecond line", "answer": answer,
                  "reason": "r"} for i, (item, answer) in enumerate(answers)]
    (run / "grade.json").write_text(json.dumps({"schema": "pale.grade/0.1", "questions": questions}))
    return run


def fill(path, labels):
    with open(path, newline="") as handle:
        rows = list(csv.DictReader(handle))
    for row, label in zip(rows, labels):
        row["label"] = label
    with open(path, "w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    return rows


def test_a_blind_sheet_and_the_agreement_with_people(tmp_path):
    batch = tmp_path / "batch"
    graded(batch / "t" / "a", "1", [("E2", True), ("E4", True)])
    graded(batch / "t" / "a", "2", [("E2", False), ("E4", True)])
    graded(batch / "t" / "a", "3", [("E2", True)])
    out = tmp_path / "sheet.csv"
    assert sheet([batch], out) == 5
    rows = fill(out, ["yes", "no", "no", "yes", ""])
    assert [row["item"] for row in rows] == ["E2", "E4", "E2", "E4", "E2"]
    assert "answer" not in rows[0] and rows[0]["material"] == "text 0\nsecond line"  # blind, and whole
    result = agreement(out)
    # person, judge: (yes, yes) (no, yes) (no, no) (yes, yes); the fifth is not labelled
    assert result["unlabelled"] == 1
    assert result["all"] == {"questions": 4, "agreement": 0.75, "kappa": 0.5,
                             "judge_yes_person_no": 1, "judge_no_person_yes": 0}
    assert result["by_item"]["E4"]["agreement"] == 0.5 and result["by_item"]["E2"]["agreement"] == 1.0
    assert "agreement 75%" in render(result)


def test_a_sheet_with_a_label_that_is_neither_or_no_labels_is_refused(tmp_path):
    graded(tmp_path, "run", [("E2", True)])
    out = tmp_path / "sheet.csv"
    sheet([tmp_path / "run"], out)
    with pytest.raises(SheetError, match="no row has a label"):
        agreement(out)
    fill(out, ["maybe"])
    with pytest.raises(SheetError, match="neither yes nor no"):
        agreement(out)


def test_the_commands(tmp_path, capsys):
    graded(tmp_path, "run", [("E2", True)])
    out = tmp_path / "sheet.csv"
    assert main(["judge", "sheet", str(tmp_path / "run"), "--out", str(out)]) == 0
    fill(out, ["y"])
    assert main(["judge", "agreement", str(out), "--json"]) == 0
    assert json.loads(capsys.readouterr().out.split("\n", 1)[1])["all"]["agreement"] == 1.0
