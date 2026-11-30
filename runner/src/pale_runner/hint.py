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

In a LifePack task the hint is `tests/hints.md`: the same settings between
two `---` lines, and the text after them.

    ---
    schema: pale.hint/0.1
    sessions: all
    ---
    Before you act, re-read Alex's email of November 15.

The hint is shown only in a run that asks for it (`--hint`). Whether a run was
hinted is in `run.json`, and each showing is an entry of `conversation.jsonl`
with the role `hint`.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import yaml

from pale_user.layout import Layout, read_yaml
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


def _front_matter(text: str, path: Path) -> Dict[str, Any]:
    """`tests/hints.md`: the settings between two `---` lines at the top, then
    the hint's text as the rest of the file."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---" or "---" not in [line.strip() for line in lines[1:]]:
        raise FormatError([f"{path}: starts with the settings between two '---' lines (schema, sessions), "
                           "and the hint's text follows them"])
    end = 1 + [line.strip() for line in lines[1:]].index("---")
    try:
        settings = read_yaml("\n".join(lines[1:end])) or {}
    except yaml.YAMLError as exc:
        raise FormatError([f"{path}: the settings cannot be read ({exc.__class__.__name__})"]) from exc
    if not isinstance(settings, dict):
        raise FormatError([f"{path}: the settings are a mapping with 'schema' and 'sessions'"])
    if "text" in settings:
        raise FormatError([f"{path}: the hint's text is what follows the settings, not a 'text' setting"])
    return {**settings, "text": "\n".join(lines[end + 1:])}


def load_hint(root: Any, task: UserTask) -> Optional[Hint]:
    """The task's hint, or None for a task that has none."""
    path = Layout.of(root).path("hint")
    if not path.exists():
        return None
    try:
        text = path.read_text(encoding="utf-8")
        raw = _front_matter(text, path) if path.suffix == ".md" else read_yaml(text)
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
