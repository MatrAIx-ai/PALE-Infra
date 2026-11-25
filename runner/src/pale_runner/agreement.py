"""How often the judge agrees with people.

A rubric's check may ask the judge a yes-or-no question about material it
chose (grading.py). Whether the judge can be trusted is measured against
people: they answer the same questions from the same material, without seeing
the judge's answer, and the two are compared.

- `sheet` writes the questions of graded runs to a CSV, one row each: a key,
  the item, the question, the material, and an empty `label` for the person
  (yes or no). The judge's answer is not in the sheet.
- `agreement` reads a filled sheet, looks up the judge's answer for each key
  in the run's grade.json, and counts: agreement, Cohen's kappa, the judge's
  wrong yeses and wrong noes, by item as well as in all.

A judge's error rate is known only for the questions people answered, and
only as well as the people agree among themselves; two people labelling the
same sheet show that.
"""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any, Dict, List, Sequence

from pale_runner.grading import GRADE

COLUMNS = ("key", "item", "question", "material", "label")
YES, NO = ("yes", "y", "true", "1"), ("no", "n", "false", "0")


class SheetError(Exception):
    pass


def _grades(runs: Sequence[Any]) -> List[Path]:
    """Every grade.json at or below the given directories."""
    found: List[Path] = []
    for root in map(Path, runs):
        found += [root / GRADE] if (root / GRADE).is_file() else sorted(root.rglob(GRADE))
    return found


def sheet(runs: Sequence[Any], out: Any) -> int:
    """Write the sheet; return the number of questions in it."""
    rows = []
    for path in _grades(runs):
        grade = json.loads(path.read_text(encoding="utf-8"))
        for index, asked in enumerate(grade.get("questions") or []):
            rows.append({"key": f"{path.parent}#{index}", "item": asked["item"], "question": asked["question"],
                         "material": asked["material"], "label": ""})
    with open(out, "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    return len(rows)


def _label(text: str, where: str) -> Any:
    value = (text or "").strip().lower()
    if not value:
        return None
    if value in YES:
        return True
    if value in NO:
        return False
    raise SheetError(f"{where}: label '{text}' is neither yes nor no")


def _judged(key: str) -> bool:
    run, _, index = key.rpartition("#")
    path = Path(run) / GRADE
    if not path.is_file() or not index.isdigit():
        raise SheetError(f"key '{key}': no grade.json at {run}")
    questions = json.loads(path.read_text(encoding="utf-8")).get("questions") or []
    if int(index) >= len(questions):
        raise SheetError(f"key '{key}': the grade has {len(questions)} question(s)")
    return bool(questions[int(index)]["answer"])


def _count(pairs: List[tuple]) -> Dict[str, Any]:
    """pairs: (person, judge). Agreement, Cohen's kappa, and the judge's errors."""
    n = len(pairs)
    agree = sum(1 for person, judge in pairs if person == judge)
    wrong_yes = sum(1 for person, judge in pairs if judge and not person)
    wrong_no = sum(1 for person, judge in pairs if person and not judge)
    p_person = sum(1 for person, _ in pairs if person) / n
    p_judge = sum(1 for _, judge in pairs if judge) / n
    chance = p_person * p_judge + (1 - p_person) * (1 - p_judge)
    observed = agree / n
    kappa = None if chance == 1 else round((observed - chance) / (1 - chance), 4)
    return {"questions": n, "agreement": round(observed, 4), "kappa": kappa,
            "judge_yes_person_no": wrong_yes, "judge_no_person_yes": wrong_no}


def agreement(path: Any) -> Dict[str, Any]:
    """Compare a filled sheet with the judge's answers."""
    with open(path, newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        missing = [column for column in ("key", "item", "label") if column not in (reader.fieldnames or [])]
        if missing:
            raise SheetError(f"{path}: the sheet has no column {missing}")
        rows = list(reader)
    pairs: Dict[str, List[tuple]] = {}
    unlabelled = 0
    for number, row in enumerate(rows, start=2):
        person = _label(row["label"], f"{path}, row {number}")
        if person is None:
            unlabelled += 1
            continue
        pairs.setdefault(row["item"], []).append((person, _judged(row["key"])))
    every = [pair for listed in pairs.values() for pair in listed]
    if not every:
        raise SheetError(f"{path}: no row has a label")
    return {"schema": "pale.judge-agreement/0.1", "sheet": str(path), "unlabelled": unlabelled,
            "all": _count(every), "by_item": {item: _count(listed) for item, listed in sorted(pairs.items())}}


def render(result: Dict[str, Any]) -> str:
    def line(name: str, counted: Dict[str, Any]) -> str:
        kappa = "-" if counted["kappa"] is None else f"{counted['kappa']:g}"
        return (f"  {name:<8} {counted['questions']:>4} questions  agreement {counted['agreement']:.0%}  kappa {kappa}  "
                f"judge yes/person no {counted['judge_yes_person_no']}  judge no/person yes {counted['judge_no_person_yes']}")
    out = [line("all", result["all"])] + [line(item, counted) for item, counted in result["by_item"].items()]
    if result["unlabelled"]:
        out.append(f"  {result['unlabelled']} row(s) without a label were left out")
    return "\n".join(out)
