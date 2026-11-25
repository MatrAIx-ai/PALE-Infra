"""A new task from the template: `pale-run new <directory>`.

The template (`template/` next to this file) is a whole task that runs as it
stands: two sessions in the Messages App, a fact the agent has to ask for, an
event that depends on what the agent did, a rubric with its checks, a hint, a
reference solution and a control. An author replaces its story one part at a
time and runs the checks after each part (docs/first-task.md).
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path
from typing import Optional

TEMPLATE = Path(__file__).resolve().parent / "template"
# What a task's name may hold: it is written into task.toml as it is.
NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]*$")


def new_task(target: Path, name: Optional[str] = None) -> str:
    """Copy the template into `target`, which must not exist or be empty, and
    name the task `name` (default: the directory's name). Returns the name."""
    target = Path(target)
    name = name or target.resolve().name
    if not NAME.match(name):
        raise ValueError(f"{name!r} cannot be a task's name: use letters, digits and . _ / -, "
                         "starting with a letter or a digit")
    if target.exists() and (not target.is_dir() or any(target.iterdir())):
        raise ValueError(f"{target} already exists and is not an empty directory")
    shutil.copytree(TEMPLATE, target, dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    toml = target / "task.toml"
    toml.write_text(toml.read_text(encoding="utf-8").replace("{name}", name), encoding="utf-8")
    # The starting state's id in meta.json, after the task's directory.
    meta = target / "environment" / "workspace" / "meta.json"
    snapshot = re.sub(r"[^a-z0-9._-]+", "-", target.resolve().name.lower()).strip("-._") or "task"
    meta.write_text(meta.read_text(encoding="utf-8").replace('"my-task-initial"', f'"{snapshot}-initial"'),
                    encoding="utf-8")
    return name
