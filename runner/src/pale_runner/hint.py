"""The task's hint, and the one place it is shown.

A task's author writes one hint: a short text that points the agent to the
records holding the decisive facts. A task is run without it to measure the
agent, and with it to show that the task can be done. The two kinds of run
must differ in the hint and in nothing else, and every model must be shown it
in the same way. So the hint is not something an agent's adapter adds to its
own prompt. The runner puts it into the conversation, as the first entry of a
session, and every agent receives it as it receives everything else: in the
session's items.

`hint.yaml` in the task directory:

    schema: pale.hint/0.1
    sessions: all            # or a list of session ids
    text: Before you act, re-read Alex's email of November 15.

The hint is shown only in a run that asks for it (`--hint`). Whether a run was
hinted is in `run.json`, and each showing is an entry of `conversation.jsonl`
with the role `hint`.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, List, Optional, Tuple

import yaml

from pale_user.schema import FormatError, UserTask

HINT = "hint.yaml"
SCHEMA = "pale.hint/0.1"
ALL = "all"
ROLE = "hint"  # the role of the entry in the conversation


@dataclass(frozen=True)
class Hint:
    text: str
    sessions: Tuple[str, ...]  # the sessions it is shown at the start of

    def shown_in(self, session: str) -> bool:
        return session in self.sessions


def load_hint(root: Any, task: UserTask) -> Optional[Hint]:
    """The task's hint, or None for a task that has none."""
    path = Path(root) / HINT
    if not path.exists():
        return None
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise FormatError([f"{path}: cannot be read ({exc.__class__.__name__})"]) from exc
    problems: List[str] = []
    if not isinstance(raw, dict):
        raise FormatError([f"{path}: expected a mapping with 'schema', 'sessions' and 'text'"])
    if raw.get("schema") != SCHEMA:
        problems.append(f"{path}: 'schema' must be {SCHEMA}")
    unknown = sorted(set(raw) - {"schema", "sessions", "text"})
    if unknown:
        problems.append(f"{path}: unknown keys {unknown}")
    text = raw.get("text")
    if not isinstance(text, str) or not text.strip():
        problems.append(f"{path}: 'text' is the hint's exact wording and cannot be empty")
    listed = raw.get("sessions")
    if listed == ALL:
        sessions = tuple(task.sessions)
    elif isinstance(listed, list) and listed and all(isinstance(name, str) for name in listed):
        sessions = tuple(name for name in task.sessions if name in listed)
        missing = sorted(set(listed) - set(task.sessions))
        if missing:
            problems.append(f"{path}: 'sessions' names {missing}, which are not sessions of this task")
    else:
        sessions = ()
        problems.append(f"{path}: 'sessions' is '{ALL}' or a list of session ids")
    if problems:
        raise FormatError(problems)
    return Hint(text=" ".join(text.split()), sessions=sessions)
