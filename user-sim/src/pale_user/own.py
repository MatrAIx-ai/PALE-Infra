"""A task's own code for its simulated user.

The rules of `script.json` say what a person knows, allows and asks for, and
a model or the rules play them. Some tasks need a person that no rule here
describes: facts that come true at an hour of the simulated day, a fixed
reading of the agent's words that the task pins with its tests. Such a task
brings its user as code, in `context/user/simulator.py`:

    from pale_user.simulator import Simulator, standard_simulator

    class Maren(Simulator):
        def step(self, state, session, event):   # one message of the agent; returns a TurnResult
            ...
            return super().step(state, session, event)

    def make_simulator(task, model, reader):
        return Maren(task)

`make_simulator` is given what every command is (`--user`, `--reader`: None or
the name of a model) and returns a `Simulator` or a subclass of it. Every
command that plays the user then plays this one: a run, a batch, `validate`,
`replay`, the author's self-tests. `standard_simulator(task, model, reader)`
is the user the task would have without the file, for code that only changes
something of it. Beside what a Simulator has, `self.environment` shows the
person's Apps (`data(app)`), and the assistant's calls so far (`calls()`).

The code is the task's and is trusted as its checks are (tests/): it runs in
the runner's own process. It decides from what it is given, so that the same
run gives the same user, and uses a model only through `pale_user.llm`, as
the simulator's `player` or `asker`, so that the record can name it. A run's
record has the file and its digest (`user_code` in run.json).
"""

from __future__ import annotations

import hashlib
import sys
import types
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from pale_user.layout import Layout
from pale_user.schema import FormatError

MAKER = "make_simulator"


@dataclass(frozen=True)
class UserCode:
    name: str  # the file, relative to the task's directory
    sha256: str
    maker: Callable[..., Any]

    def to_dict(self) -> Dict[str, str]:
        return {"file": self.name, "sha256": self.sha256}

    def make(self, task: Any, model: Optional[str], reader: Optional[str]) -> Any:
        """The task's user. What its code raises is told as a defect of the task, with the place."""
        from pale_user.simulator import Simulator

        try:
            made = self.maker(task, model, reader)
        except FormatError:
            raise
        except Exception as exc:  # noqa: BLE001 - whatever a task's code does, it is named
            raise FormatError([f"{self.name}: {MAKER} failed ({exc.__class__.__name__}: {exc})"]) from exc
        if not isinstance(made, Simulator):
            raise FormatError([f"{self.name}: {MAKER} returned {type(made).__name__}, not a pale_user Simulator"])
        made.code = self.to_dict()
        return made


def load_code(root: Any) -> Optional[UserCode]:
    """The task's code for its user, or None when it has none."""
    layout = Layout.of(root)
    name, path = layout.name("user_code"), layout.path("user_code")
    if not path.is_file():
        return None
    try:
        source = path.read_bytes()
        digest = hashlib.sha256(source).hexdigest()
        # A module of its own name for each file and content: a batch plays several tasks in one process,
        # and nothing is written beside the task, as an import would (__pycache__).
        key = hashlib.sha256(f"{path.resolve()}\0{digest}".encode()).hexdigest()[:16]
        module = types.ModuleType(f"pale_task_user_{key}")
        module.__file__ = str(path)
        sys.modules[module.__name__] = module
        exec(compile(source, str(path), "exec"), module.__dict__)  # noqa: S102
    except Exception as exc:  # noqa: BLE001
        raise FormatError([f"{name}: cannot be loaded ({exc.__class__.__name__}: {exc})"]) from exc
    maker = getattr(module, MAKER, None)
    if not callable(maker) or getattr(maker, "__module__", None) != module.__name__:
        raise FormatError([f"{name}: defines no function {MAKER}(task, model, reader) that returns the task's user"])
    return UserCode(name=name, sha256=digest, maker=maker)
