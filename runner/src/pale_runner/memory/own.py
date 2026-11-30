"""The memory an agent's own program keeps (`--memory own`).

Some harnesses are whole personal agents, with a memory of their own: files
they write during a conversation and tidy after it. The runner's memories
would be a second one beside it. With `own` the runner shows the agent nothing
of earlier conversations and leaves remembering to the program:

- the program has a folder of its own for the whole run (PALE_AGENT_STATE,
  which every `exec:` harness is given), kept in the record as `agent-state/`;
- when a conversation has ended, the program is started once more with that
  conversation and no tools (`phase: after_session`), to write what it keeps
  of it. The conversations from before the task come to it the same way,
  before the first session, as they come to every memory.

What each of these starts used and what the folder held afterwards (every
file with its SHA-256) is written to `memory.jsonl`. A start that failed is a
fault of the run: what the program then remembers is not what it would have.
"""

from __future__ import annotations

from typing import Any, Dict, List

from pale_user.llm import LLMError

from pale_runner.memory import OWN, Memory


class Own(Memory):
    name = OWN

    def __init__(self, agent: Any) -> None:
        if not callable(getattr(agent, "after_session", None)):
            raise ValueError("the memory own is the one the agent's own program keeps: it needs an agent given as "
                             "exec:<command> (docs/agent-interface.md)")
        self.agent = agent
        self.starts = 0
        self.failures: List[str] = []

    def remember(self, session: Dict[str, Any]) -> None:
        self.starts += 1
        try:
            done = self.agent.after_session(session)
        except LLMError as exc:
            self.failures.append(f"{session.get('session')}: {exc}")
            self.note(operation="after_session", error=f"{exc.__class__.__name__}: {exc}")
            return
        self.note(operation="after_session", usage=done.get("usage"), state=done.get("state"))

    def recall(self, now: Dict[str, Any]) -> List[Dict[str, Any]]:
        return []

    def served(self) -> Dict[str, Any]:
        return {"program": {"starts": self.starts, "failed": len(self.failures)}}

    def faults(self) -> List[str]:
        return [f"after_session_error: {len(self.failures)} of {self.starts} starts failed"] if self.failures else []
