"""Where each part of a task is written.

Two layouts are read, and they hold the same things:

- **LifePack 1.0** (`docs/lifepack-task-format.md` of the public repository,
  2026-11-24), the format tasks are delivered in. A task is
  `tasks/<task-id>/` of a package. Its first request is `instruction.md`;
  every session is in `context/timeline.yaml`, a later one with its own
  `opening`; the Apps' data is under `environment/workspace/`, and what the
  agent may do in them is `context/permissions.yaml`.
- **The draft layout** this repository started with: one Harbor step per
  session (`[[steps]]` in `task.toml`, `steps/<session>/instruction.md`),
  each App's data and policies in `context/apps/<app>.json`.

LifePack fixes which file holds what and leaves what is inside to the
implementation that reads it; inside, the files are those of this
repository (docs/lifepack.md). A directory is LifePack when it has
`instruction.md` and no `steps/`, and the draft layout otherwise. A task with
the user's side only (no Apps, so not runnable) is LifePack without
`environment/`.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

DRAFT = "pale-draft"
LIFEPACK = "lifepack-1.0"


class _TimesAsWritten(yaml.SafeLoader):
    """YAML without its own reading of times: a time is the text that was written."""


_TimesAsWritten.yaml_implicit_resolvers = {
    first: [(tag, pattern) for tag, pattern in resolvers if tag != "tag:yaml.org,2002:timestamp"]
    for first, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()}


def read_yaml(text: str) -> Any:
    """A task's YAML. A time is read as its text whether or not it is in quotes
    (`at: 2027-03-11T10:00:00-05:00` and `at: "2027-03-11T10:00:00-05:00"` are
    the same), so that its offset and its spelling are the author's: YAML's own
    reading makes an unquoted one a date object, and drops both."""
    return yaml.load(text, Loader=_TimesAsWritten)


@dataclass(frozen=True)
class Layout:
    kind: str
    root: Path

    @classmethod
    def of(cls, root: Any) -> "Layout":
        root = Path(root)
        # A LifePack task has its instruction at its top; the draft layout has one in each session's
        # folder under steps/ and none there. A LifePack task written for Harbor to run a session a
        # step (`pale-run lifepack steps`) has both, and is a LifePack task.
        lifepack = (root / "instruction.md").is_file()
        return cls(kind=LIFEPACK if lifepack else DRAFT, root=root)

    @property
    def lifepack(self) -> bool:
        return self.kind == LIFEPACK

    def path(self, part: str) -> Path:
        return self.root / self.name(part)

    def name(self, part: str) -> str:
        """The file of `part`, relative to the task's directory."""
        return (_LIFEPACK if self.lifepack else _DRAFT)[part]


# The parts both layouts have, and where each keeps them.
_SHARED = {
    "task": "task.toml",
    "timeline": "context/timeline.yaml",
    "persona": "context/user/persona.json",
    "goals": "context/user/goals.json",
    "user_code": "context/user/simulator.py",  # optional: the task's own code for its user (own.py)
    "solutions": "solution",
}
_DRAFT = {
    **_SHARED,
    "script": "context/user/history.yaml",  # facts, approvals and the other rules of the user
    "past": "context/past.yaml",  # conversations from before the task
    "apps": "context/apps",  # <app>.json: data, binding, policies, bundle
    "messaging": "context/messaging.json",
    "rubric": "tests/rubric.yaml",
    "checks": "tests/checks.py",
    "hint": "hint.yaml",
    "selftest": "context/user/selftest.yaml",  # the author's cases of the user's side
}
_LIFEPACK = {
    **_SHARED,
    "instruction": "instruction.md",
    "script": "context/user/script.json",
    "past": "context/user/history.json",
    "permissions": "context/permissions.yaml",
    "workspace": "environment/workspace",
    "meta": "environment/workspace/meta.json",
    "messaging": "environment/workspace/messaging.json",
    "rubric": "tests/rubrics.yaml",
    "checks": "tests/test_outcomes.py",
    "hint": "tests/hints.md",
    # The author's cases of the user's side: tests of the task, which the
    # simulated user does not read, so with the others rather than in context/user/.
    "selftest": "tests/user-selftest.yaml",
}

# The schema each user-side file declares, by layout. The contents are the
# same in both; LifePack names them for where they now are.
SCHEMAS = {
    DRAFT: {"script": "pale.user.history/0.1", "past": "pale.past/0.1"},
    LIFEPACK: {"script": "pale.user.script/0.1", "past": "pale.user.past/0.1"},
}
