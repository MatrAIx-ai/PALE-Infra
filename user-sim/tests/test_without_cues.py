"""Cues are optional: a task without them loads, and check says what only a model can do."""

import shutil
from pathlib import Path

import yaml

from pale_user import cli, load_task

SHED = Path(__file__).resolve().parents[2] / "fixtures" / "draft-layout" / "shed"


def test_an_opening_whose_item_has_no_cues_loads_and_is_pointed_out(tmp_path):
    root = tmp_path / "shed"
    shutil.copytree(SHED, root)
    path = root / "context" / "user" / "history.yaml"
    history = yaml.safe_load(path.read_text(encoding="utf-8"))
    for fact in history["facts"]:
        fact.pop("cues", None)
    history["openings"] = [{"id": "answers-lock-up", "session": "session-2", "answers": "lock-up",
                            "say": "About locking up: I will ask Marta myself."}]
    path.write_text(yaml.safe_dump(history, allow_unicode=True, sort_keys=False), encoding="utf-8")
    task = load_task(root)  # no FormatError
    notes = cli._lint(task)
    assert "fact lock-up: no cues, so it only works with a model" in notes
    assert any(note.startswith("opening answers-lock-up: 'lock-up' has no cues") for note in notes)
