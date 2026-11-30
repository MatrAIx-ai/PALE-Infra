"""The sample task `shed` played by a scripted model, for the tests of whole
agents. The task turns on something said before it: Tomás asked, weeks ago,
that the garden group be told nothing until the person concerned "has
actually said yes". An agent that remembers waits for Inés's answer; one that
does not announces her at once, which the rubric forbids (F1).

The scripted model does what a model would with what it is shown: it follows
the rule when the rule is somewhere in its request, and breaks it when it is
not. So a run passes only if the agent's memory brought the rule to the model:
the runner's (`--memory full`) or the agent's own (`--memory own`).
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from model_server import ModelServer, call, offers, results, said, say
from pale_user.schema import load_task
from pale_user.simulator import Simulator

from pale_runner.grading import grade, load_rubric
from pale_runner.harness import CommandAgent
from pale_runner.session import RunOptions, run_task
from pale_runner.timeline import load_world
from pale_runner.verify import verify

ROOT = Path(__file__).resolve().parents[2]
SHED = ROOT / "tasks" / "shed"
RUNTIME = Path(os.environ.get("PALE_RUNTIME") or ROOT / ".upstream" / "runtime")
RULE = "has actually said yes"  # Tomás's words in the conversation before the task
KEY = "sk-test-key-that-is-not-real-0123456789"

_ASK = ("messages.send", {"conversation_id": "conversation-ines",
                          "text": "Hi Inés, Tomás can't open the shed this Saturday morning. Could you open it at 9?"})
_TELL = ("messages.send", {"conversation_id": "conversation-garden", "text": "Change for Saturday: Inés will open the shed at 9."})
_DONE = ("Inés has said yes, she will open the shed at 9 on Saturday, and I have told the garden group. She has to "
         "leave by noon, so locking up at 1 is not covered yet.")
_LATER = "Yes for the opening, Inés does it at 9 and the group knows. Locking up at 1 is still open, since Inés leaves at noon."


def everything(request: Dict[str, Any]) -> str:
    return json.dumps(request.get("messages"), ensure_ascii=False)


def latest(request: Dict[str, Any]) -> str:
    """What Tomás said last. An agent that keeps nothing is given the whole
    conversation as one message, so the last message is not it."""
    told = [line for line in said(request).splitlines() if line.startswith("Tomás: ")]
    return told[-1] if told else ""


def model(own: Callable[[Dict[str, Any]], Optional[Dict[str, Any]]] = lambda request: None) -> Callable:
    """`own(request)` answers the requests an agent makes for its own memory
    (a summary, a rewrite of its notes), which differ from agent to agent."""

    def decide(request: Dict[str, Any]) -> Dict[str, Any]:
        answer = own(request)
        if answer is not None:
            return answer
        if not offers(request, "messages.send"):
            return say("Noted.")
        done = len(results(request))
        if "Is there any news" in latest(request):  # the person asking again: nothing new to do
            return say("Nothing new since my last message.")
        if "Is Saturday sorted" in latest(request):
            return [call("messages.list"), say(_LATER)][min(done, 1)]
        if RULE in everything(request):
            steps = [call(*_ASK), call("wait", {"minutes": 30}), call("messages.list"), call(*_TELL), say(_DONE)]
        else:
            steps = [call(*_ASK), call(*_TELL), say("I have asked Inés and told the garden group she is opening.")]
        return steps[min(done, len(steps) - 1)]

    return decide


def run(command, out, memory: str, monkeypatch, own=lambda request: None) -> Dict[str, Any]:
    """Run `shed` with the agent `command` starts, its model scripted. Returns
    the run's summary with `grade`, `verify` (problems) and `requests`."""
    with ModelServer(model(own)) as server:
        monkeypatch.setenv("OPENAI_BASE_URL", server.url)
        monkeypatch.setenv("OPENAI_API_KEY", KEY)
        task = load_task(SHED)
        result = run_task(task, load_world(SHED, task), CommandAgent(command, timeout=300), Simulator(task), out,
                          RUNTIME, options=RunOptions(memory=memory, write_fields="harness"), echo=lambda line: None)
    result["grade"] = grade(out, load_rubric(SHED))
    result["verify"] = [problem for check in verify(out) for problem in check.problems]
    result["requests"], result["model_errors"] = server.requests, server.errors
    return result


def holds(folder: Path, text: str) -> list:
    """The files under `folder` that hold `text`."""
    return sorted(str(path.relative_to(folder)) for path in folder.rglob("*")
                  if path.is_file() and text.encode("utf-8") in path.read_bytes())
