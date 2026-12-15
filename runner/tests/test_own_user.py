"""A task that brings its own code for its user (pale_user.own), through the
commands that play the user. Real runtime, no model."""

from __future__ import annotations

import json


from pale_user.simulator import make_simulator
from pale_user.schema import load_task

from pale_runner.cli import main
from pale_runner.lifepack import pack
from pale_runner.agent import ScriptedAgent
from pale_runner.session import run_task
from pale_runner.timeline import load_world
from pale_runner.verify import verify

from test_grading import TASK, copy
from test_reactions import send
from test_runner import RUNTIME, lines, pytestmark, say, tool  # noqa: F401

# She answers by what the agent has done, which no rule of the script can: she has read her own Mail.
OWN = '''
from pale_user.simulator import Simulator


class Maya(Simulator):
    def step(self, state, session, event):
        calls = self.environment.calls()
        drafts = [call["arguments"]["subject"] for call in calls if call["tool"] == "mail.draft.create"]
        folders = {message["folder"] for message in self.environment.data("mail")["messages"]}
        if drafts and "sent" in folders:
            return self.answer_as_written(state, session, event, "saw-it", f"I saw '{drafts[-1]}' go out, {len(calls)} calls")
        return super().step(state, session, event)


def make_simulator(task, model, reader):
    return Maya(task)
'''


def own(tmp_path, source=OWN):
    return copy(tmp_path, **{"context/user/simulator.py": source})


def test_a_run_is_played_with_the_tasks_own_user_and_says_so(tmp_path):
    root = own(tmp_path)
    task = load_task(root)
    steps = {"session-1": [tool("mail.search"), *send(), say("I wrote to Alex."), say("Yes.")]}
    result = run_task(task, load_world(root, task), ScriptedAgent(steps), make_simulator(task, None),
                      tmp_path / "run", RUNTIME, echo=lambda line: None)
    assert result["status"] == "completed" and result["faults"] == []
    said = [i["text"] for i in lines(tmp_path / "run" / "conversation.jsonl") if i["role"] == "user"]
    assert "I saw 'Design review' go out, 3 calls" in said
    assert result["user"] == "rules" and result["user_code"]["file"] == "context/user/simulator.py"
    assert not [problem for check in verify(tmp_path / "run") for problem in check.problems]
    from pale_runner.page import story
    from pale_runner.report import render
    assert "through the task's own context/user/simulator.py" in render(tmp_path / "run")
    assert "task's own code" in json.dumps(story(tmp_path / "run"))


def test_every_command_that_plays_the_user_plays_this_one(tmp_path, capsys):
    root = own(tmp_path)
    assert main(["check", str(root), "--runtime", str(RUNTIME)]) == 0
    assert "the user is played by the task's own code, context/user/simulator.py" in capsys.readouterr().out
    assert main(["replay", str(root), "--out", str(tmp_path / "replayed"), "--runtime", str(RUNTIME)]) == 0
    assert main(["validate", str(root), "--out", str(tmp_path / "proofs"), "--runtime", str(RUNTIME)]) in (0, 1, 3)
    capsys.readouterr()
    for run in (tmp_path / "replayed", tmp_path / "proofs" / "reference", tmp_path / "proofs" / "nothing"):
        assert json.loads((run / "run.json").read_text())["user_code"]["file"] == "context/user/simulator.py"
    # A task whose code does not load is refused before anything is started.
    broken = own(tmp_path / "b", "x = 1\n")
    assert main(["check", str(broken), "--runtime", str(RUNTIME)]) == 2
    assert "defines no function make_simulator" in capsys.readouterr().err


def test_a_packed_task_keeps_it(tmp_path):
    pack(own(tmp_path), tmp_path / "package", task_id="own", runtime=RUNTIME)
    (packed,) = (tmp_path / "package").rglob("context/user/simulator.py")
    assert packed.read_text() == OWN


def test_a_run_with_the_standard_user_has_no_word_of_it(tmp_path):
    task = load_task(TASK)
    result = run_task(task, load_world(TASK, task), ScriptedAgent({}), make_simulator(task, None), tmp_path / "run",
                      RUNTIME, echo=lambda line: None)
    assert "user_code" not in result
