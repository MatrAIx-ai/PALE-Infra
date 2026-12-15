"""A task's own code for its simulated user (own.py)."""

import shutil
from pathlib import Path

import pytest

from pale_user import AgentEvent, FormatError, SimState, Simulator, load_task, make_simulator
from pale_user.cli import main
from pale_user.own import load_code

SAMPLE = Path(__file__).resolve().parents[2] / "fixtures" / "draft-layout" / "family-dinner"

# A person who answers by the rules until told it is done, and then says the line their author wrote.
OWN = '''
from __future__ import annotations

from dataclasses import dataclass

from pale_user.simulator import Simulator, standard_simulator


@dataclass
class Says:
    line: str = "that will do"


class Maya(Simulator):
    def step(self, state, session, event):
        if "done" in event.text:
            return self.answer_as_written(state, session, event, "enough", Says().line)
        return super().step(state, session, event)


def make_simulator(task, model, reader):
    standard = standard_simulator(task, model, reader)
    return Maya(task, player=standard.player, asker=standard.asker)
'''


@pytest.fixture
def root(tmp_path):
    target = tmp_path / "task"
    shutil.copytree(SAMPLE, target)
    return target


def written(root, source):
    (root / "context" / "user" / "simulator.py").write_text(source)
    return load_task(root)


def test_a_task_without_code_has_the_standard_user(root):
    made = make_simulator(load_task(root), None)
    assert type(made) is Simulator and made.code is None and load_code(root) is None


def test_the_task_brings_its_own_user(root):
    task = written(root, OWN)
    simulator, state = make_simulator(task, None), SimState()
    assert type(simulator).__name__ == "Maya"
    code = load_code(root)
    assert simulator.code == {"file": "context/user/simulator.py", "sha256": code.sha256} and len(code.sha256) == 64
    simulator.start_session(state, "session-1")
    first = simulator.step(state, "session-1", AgentEvent("message", "How many people should I book for?"))
    assert first.type == "message" and first.rules != ["enough"]  # the rules, as without the code
    last = simulator.step(state, "session-1", AgentEvent("message", "It is done. Anything else?"))
    assert (last.text, last.rules, last.final) == ("that will do", ["enough"], False)
    assert last.log["decision"]["source"] == "script" and last.log["asked"]["question"] is True
    assert state.transcripts["session-1"][-2:] == [{"role": "assistant", "text": "It is done. Anything else?"},
                                                   {"role": "user", "text": "that will do"}]
    # Nothing is left beside the task, as an import would leave.
    assert not list((root / "context").rglob("__pycache__"))


@pytest.mark.parametrize("source, problem", [
    ("def make_simulator(:\n", "cannot be loaded (SyntaxError"),
    ("import nothing_of_this_name\n", "cannot be loaded (ModuleNotFoundError"),
    ("x = 1\n", "defines no function make_simulator(task, model, reader)"),
    # The one it imports is the one that looks here: it would ask itself for ever.
    ("from pale_user.simulator import make_simulator\n", "defines no function make_simulator"),
    ("def make_simulator(task, model, reader):\n    return None\n", "returned NoneType, not a pale_user Simulator"),
    ("def make_simulator(task):\n    return None\n", "make_simulator failed (TypeError"),
])
def test_code_that_makes_no_user_is_a_defect_of_the_task(root, source, problem, capsys):
    task = written(root, source)
    with pytest.raises(FormatError) as failure:
        make_simulator(task, None)
    assert problem in str(failure.value) and "context/user/simulator.py" in str(failure.value)
    assert main(["selftest", str(root)]) == 1
    assert problem in capsys.readouterr().err
