"""The boundary between the user simulator and the rest of the platform.

Everything the scheduler, the agent harness and the environment exchange with
the simulator is defined here. Parts marked "reserved" carry no behavior in
version 0.1; they exist so the later timeline and infrastructure work can
connect without changing the simulator's signature.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional

# What the agent sends toward the user.
EVENT_MESSAGE = "message"  # the agent's text reply in a session the user opened
EVENT_APPROVAL = "approval_request"  # a structured request to approve one App operation
EVENT_NOTIFICATION = "notification"  # the agent contacts the user on its own (notify_user)
EVENT_KINDS = (EVENT_MESSAGE, EVENT_APPROVAL, EVENT_NOTIFICATION)

# What the simulator returns.
RESULT_MESSAGE = "message"  # the user says something
RESULT_SILENCE = "silence"  # the user does not reply
RESULT_END = "end"  # the user is done with this session and says nothing more


@dataclass(frozen=True)
class AgentEvent:
    """One thing the agent directed at the user."""

    kind: str = EVENT_MESSAGE
    text: str = ""
    # For approval requests: the App operation name as declared by the App
    # (for example "mail.send"), and its arguments.
    operation: Optional[str] = None
    arguments: Optional[Dict[str, Any]] = None
    # The agent has changed something in an App since its last message to the user. Read by the script's
    # fixed replies (`replies`): a report of something done is answered, a courtesy is not.
    changed: bool = False

    def __post_init__(self) -> None:
        if self.kind not in EVENT_KINDS:
            raise ValueError(f"unknown agent event kind: {self.kind!r}")


@dataclass(frozen=True)
class UserAction:
    """Reserved. Something the user does in an App rather than says.

    The scheduler would turn it into an environment event of the form
    {operation, payload}. Version 0.1 never emits one.
    """

    operation: str
    payload: Dict[str, Any] = field(default_factory=dict)


@dataclass
class TurnResult:
    """The simulator's answer to one agent event."""

    type: str
    text: str = ""
    # True when this message is the user's last one in the session.
    final: bool = False
    # Turn kinds of the acts in this result, for example ["answer", "followup"].
    kinds: List[str] = field(default_factory=list)
    # Ids of the rules that produced the acts.
    rules: List[str] = field(default_factory=list)
    # Problems found by the simulator's own checks. A non-empty list means the
    # run should not count as evidence about the agent.
    faults: List[str] = field(default_factory=list)
    # Observations for whoever reviews the run. They do not invalidate it:
    # for example, the agent asked something the scenario does not cover.
    notes: List[str] = field(default_factory=list)
    # Reserved: user actions in Apps, and how long the user takes to reply.
    actions: List[UserAction] = field(default_factory=list)
    reply_delay_s: Optional[float] = None
    # The full record of how the result was reached.
    log: Dict[str, Any] = field(default_factory=dict)


class Clock:
    """Reserved. The simulated time, owned by the scheduler."""

    def now(self) -> Optional[datetime]:
        return None


class FixedClock(Clock):
    def __init__(self, at: Optional[datetime]) -> None:
        self._at = at

    def now(self) -> Optional[datetime]:
        return self._at


class EnvironmentView:
    """What the person can see outside the conversation: their own Apps.

    A real person sees what arrives for them and can open their own Apps. The
    platform that runs the task gives the simulator this view. The simulator
    never acts through it and never searches it: code takes from it what the
    task's author said the person sees, and nothing else. Without a platform
    behind it the view is empty, and the person knows only what the task's
    user files say.
    """

    def arrivals(self) -> List[Dict[str, Any]]:
        """What reached the person's Apps from outside since the last call:
        `[{"app", "at", "operation", "payload"}]`, oldest first. What the
        assistant did is not among them."""
        return []

    def data(self, app: str) -> Optional[Dict[str, Any]]:
        """The App's data as it is now, or None when it cannot be seen."""
        return None

    def calls(self) -> List[Dict[str, Any]]:
        """The assistant's calls to the Apps that succeeded so far, oldest
        first: `[{"session", "seq", "at", "tool", "arguments", "result"}]`.
        The simulated user never reads them. They are here for a task's own
        code (`own.py`), whose author decides what the person has noticed."""
        return []
