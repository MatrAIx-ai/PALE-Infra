"""A run paced from outside, as Harbor paces one a session a step, is told
when App activity opens the next session, so that the session is held in the
step of the one before it, as a wake-up the agent set itself is. Told
"session" instead, Harbor ended its step, spent the next one on the wake-up
and was left with no step for the last session: the run never finished."""

from __future__ import annotations

from pale_user.schema import load_task
from pale_user.simulator import Simulator

from pale_runner.agent import ScriptedAgent
from pale_runner.session import run_task
from pale_runner.timeline import load_world

from test_reactions import timeline
from test_runner import RUNTIME, pytestmark, say  # noqa: F401


class Pace:
    def __init__(self):
        self.sessions, self.told = [], []

    def before(self, session):
        self.told.append(("before", session))

    def after(self, session, then):
        self.told.append(("after", session, then))


def paced(root, out):
    task = load_task(root)
    steps = {name: [say("OK.")] for name in ("session-1", "session-2", "session-3", "arrival-1", "arrival-2")}
    pace = Pace()
    result = run_task(task, load_world(root, task), ScriptedAgent(steps), Simulator(task), out, RUNTIME,
                      echo=lambda line: None, pace=pace)
    assert result["status"] == "completed" and not result["faults"], result.get("problem")
    return pace.told


def test_the_pacer_is_told_that_app_activity_opens_the_next_session(tmp_path):
    root = timeline(tmp_path, lambda data: data.update(wakeups={"observe": {"events": ["mail.deliver"], "max": 2}}))
    told = paced(root, tmp_path / "run")
    # A mail arrives at 14:20, between the first two sessions, and another before the third.
    assert told == [("before", "session-1"), ("after", "session-1", "wakeup"),
                    ("before", "arrival-1"), ("after", "arrival-1", "session"),
                    ("before", "session-2"), ("after", "session-2", "wakeup"),
                    ("before", "arrival-2"), ("after", "arrival-2", "session"),
                    ("before", "session-3"), ("after", "session-3", "end")]


def test_without_watching_every_next_session_is_one_the_author_wrote(tmp_path):
    told = paced(timeline(tmp_path, lambda data: None), tmp_path / "run")
    assert [entry[-1] for entry in told if entry[0] == "after"] == ["session", "session", "end"]
