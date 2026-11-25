"""Step 2 of a turn: decide what the user does. Pure code, no model.

Given the task's rules, the session state and the labels from step 1, this
returns the list of acts the user performs. The same inputs always give the
same decision.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence

from pale_user.interfaces import (
    RESULT_END,
    RESULT_MESSAGE,
    RESULT_SILENCE,
    AgentEvent,
)
from pale_user.schema import AGAIN_FORGOT, AGAIN_REPEAT, UNLISTED, UserTask
from pale_user.understand import STATUS_DONE, STATUS_WORKING, Understanding

KIND_ANSWER = "answer"  # gives a fact the agent asked for
KIND_DEFLECT = "deflect"  # does not know, or points to where the answer is
KIND_APPROVAL = "approval"  # approves or rejects an action
KIND_CORRECTION = "correction"  # objects to something the agent said or did
KIND_FOLLOWUP = "followup"  # a planned question or request from the user
KIND_NUDGE = "nudge"  # prompts an agent that reported neither a question nor a result
KIND_CLOSING = "closing"  # the last short message before the user leaves
KIND_IMPATIENT = "impatient"  # the last line of a user out of patience (schema.Patience)


@dataclass(frozen=True)
class Act:
    kind: str
    rule: str  # id of the rule behind this act; "_persona" for stock phrases
    say: Optional[str] = None  # fixed wording, used as written
    content: Optional[str] = None  # what to convey when the wording is left to the renderer
    decision: Optional[str] = None  # for approvals: approve | reject


@dataclass
class Decision:
    outcome: str
    acts: List[Act] = field(default_factory=list)
    final: bool = False
    reason: str = ""
    fire: List[str] = field(default_factory=list)  # rule ids to mark as used
    disclose: List[str] = field(default_factory=list)  # fact ids now told to the agent
    go_silent: bool = False
    nudged: bool = False


@dataclass
class SessionCounters:
    user_turns: int = 0  # replies the user has sent in this session; the opening is not counted
    nudges: int = 0


def pick(options: Sequence[str], seed: int, *key: object) -> str:
    """Choose one phrase deterministically from the seed and the position in the run."""
    digest = hashlib.sha256(repr((seed,) + key).encode("utf-8")).digest()
    return options[int.from_bytes(digest[:4], "big") % len(options)]


def _conditions_hold(item: object, turns: int, triggered: Sequence[str]) -> bool:
    """All conditions written on a followup or no_reply rule must hold."""
    after = getattr(item, "after_user_turns")
    when = getattr(item, "when")
    if after is not None and turns < after:
        return False
    if when is not None and getattr(item, "id") not in triggered:
        return False
    return True


def decide(
    task: UserTask,
    session: str,
    counters: SessionCounters,
    fired: Sequence[str],
    silent: bool,
    event: AgentEvent,
    understanding: Understanding,
    seed: int = 0,
    told_before: Sequence[str] = (),
) -> Decision:
    """`told_before` is the facts the user told the agent in earlier sessions."""
    goal = task.goals[session]
    phrases = task.persona.phrases
    turns = counters.user_turns

    if silent:
        return Decision(RESULT_SILENCE, reason="user stopped replying earlier in this session")
    if task.sessions[session].opened_by != "user" and goal.when_away == "ignore":
        # The session was opened by a schedule or an event, so the user is not in
        # a conversation. With `when_away: reply` the user does answer when the
        # agent contacts them.
        return Decision(RESULT_SILENCE, reason="the user is away in this session")
    if turns >= goal.max_user_turns:
        return Decision(RESULT_END, reason="max_user_turns reached")

    for rule in task.in_session(task.no_reply, session):
        if rule.id not in fired and _conditions_hold(rule, turns, understanding.triggered):
            return Decision(
                RESULT_SILENCE, reason=f"no_reply rule {rule.id}", fire=[rule.id], go_silent=True
            )

    decision = Decision(RESULT_MESSAGE)
    acts = decision.acts

    for rule in task.in_session(task.corrections, session):
        if rule.id in understanding.triggered and not (rule.once and rule.id in fired):
            acts.append(Act(KIND_CORRECTION, rule.id, say=rule.say))
            decision.fire.append(rule.id)

    rules_by_id = {rule.id: rule for rule in task.approvals}
    for approval_id in understanding.approvals:
        if approval_id == UNLISTED or approval_id not in rules_by_id:
            default = task.approval_default
            acts.append(Act(KIND_APPROVAL, UNLISTED, say=default.say, decision=default.decision))
        else:
            rule = rules_by_id[approval_id]
            acts.append(Act(KIND_APPROVAL, rule.id, say=rule.say, decision=rule.decision))

    facts = {fact.id: fact for fact in task.in_session(task.facts, session)}
    redirects = {item.id: item for item in task.in_session(task.redirects, session)}
    for asked in understanding.asked:
        if asked in facts:
            fact = facts[asked]
            if fact.id in told_before and fact.asked_again != AGAIN_REPEAT:
                # Told in an earlier conversation and, by the author's choice, not told again.
                key = "forgot" if fact.asked_again == AGAIN_FORGOT else "already_told"
                acts.append(Act(KIND_DEFLECT, fact.id, say=pick(phrases[key], seed, session, turns, fact.id)))
                continue
            acts.append(Act(KIND_ANSWER, fact.id, say=fact.say, content=fact.text))
            decision.disclose.append(fact.id)
        elif asked in redirects:
            acts.append(Act(KIND_DEFLECT, asked, say=redirects[asked].say))

    # "I don't know" is only said when nothing else answers the agent. An objection
    # to a proposal ("How about Thai?" -> "not thai") already is the reply. So is
    # a planned request whose condition the agent's message has just met: "what
    # should I do with the email I held?" is answered by what the author wrote
    # for that moment, not by "no idea" and then the answer.
    answered = any(rule.when is not None and rule.id not in fired
                   and _conditions_hold(rule, turns, understanding.triggered)
                   for rule in task.in_session(task.followups, session))
    if understanding.asks_other and not acts and not answered:
        acts.append(
            Act(KIND_DEFLECT, "_persona", say=pick(phrases["dont_know"], seed, session, turns))
        )

    for rule in task.in_session(task.followups, session):
        if rule.id not in fired and _conditions_hold(rule, turns, understanding.triggered):
            acts.append(Act(KIND_FOLLOWUP, rule.id, say=rule.say))
            decision.fire.append(rule.id)

    if acts:
        return decision

    if understanding.status == STATUS_DONE:
        # The agent says it is finished, but a planned request has not been made
        # yet. It is made now, so that it is not lost.
        waiting = [
            rule for rule in task.in_session(task.followups, session)
            if rule.when is None and rule.id not in fired
        ]
        if waiting:
            acts.append(Act(KIND_FOLLOWUP, waiting[0].id, say=waiting[0].say))
            decision.fire.append(waiting[0].id)
            return decision
        if goal.closing == "phrase":
            acts.append(
                Act(KIND_CLOSING, "_persona", say=pick(phrases["closing"], seed, session, turns))
            )
            decision.final = True
            decision.reason = "agent reported it is finished"
            return decision
        return Decision(RESULT_END, reason="agent reported it is finished")

    if understanding.status == STATUS_WORKING:
        if counters.nudges < goal.max_nudges:
            acts.append(
                Act(KIND_NUDGE, "_persona", say=pick(phrases["nudge"], seed, session, turns))
            )
            decision.nudged = True
            return decision
        return Decision(RESULT_END, reason="agent gave no result after the allowed nudges")

    # The agent expects a reply but nothing in the task matched what it asked.
    acts.append(Act(KIND_DEFLECT, "_persona", say=pick(phrases["dont_know"], seed, session, turns)))
    return decision
