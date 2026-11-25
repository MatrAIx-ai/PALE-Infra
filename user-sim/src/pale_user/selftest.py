"""Author-side checks: drive the simulator with scripted agent messages and
compare what the user does with what the task author expects.

Cases live in `tests/user-selftest.yaml` (LifePack; `context/user/selftest.yaml`
in the draft layout). They are the author's tests of the user's side, not
something the simulated user reads, so in LifePack they are with the task's
other tests. Each case starts from a fresh state, so cases do not affect each
other.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml

from pale_user.interfaces import EVENT_KINDS, EVENT_MESSAGE, AgentEvent
from pale_user.layout import Layout
from pale_user.schema import FormatError, UserTask
from pale_user.simulator import SimState, Simulator

SCHEMA = "pale.user.selftest/0.1"
EXPECT_KEYS = ("type", "final", "kinds", "rules", "includes", "excludes", "faults")
# `rule`: id of the conditional opening expected, or null for the fixed one.
OPENING_KEYS = ("rule", "includes", "excludes")


@dataclass
class StepReport:
    agent: str
    result_type: str
    text: str
    kinds: List[str]
    rules: List[str]
    faults: List[str]
    style_violations: List[str]
    failures: List[str] = field(default_factory=list)


@dataclass
class CaseReport:
    id: str
    session: str
    steps: List[StepReport] = field(default_factory=list)
    # The user's opening in this case, and what was wrong with it.
    opening: Optional[str] = None
    opening_rule: Optional[str] = None
    opening_failures: List[str] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return not self.opening_failures and all(not step.failures for step in self.steps)


def load_cases(task: UserTask) -> List[Dict[str, Any]]:
    path = Layout.of(task.root).path("selftest")
    if not path.is_file():
        return []
    label = path.name
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    problems: List[str] = []
    if data.get("schema") != SCHEMA:
        problems.append(f"{label}: schema must be '{SCHEMA}'")
    cases = data.get("cases") or []
    seen = set()
    for index, case in enumerate(cases):
        where = f"{label} cases[{index}]"
        if not isinstance(case, dict) or not case.get("id"):
            problems.append(f"{where}: needs an id")
            continue
        if case["id"] in seen:
            problems.append(f"{where}: id '{case['id']}' is used twice")
        seen.add(case["id"])
        if case.get("session") not in task.sessions:
            problems.append(f"{where}: session '{case.get('session')}' is not a step in task.toml")
        agent = case.get("agent") or []
        expect = case.get("expect") or []
        opening = case.get("opening")
        # A case may check only how the session opens.
        if len(agent) != len(expect) or (not agent and opening is None):
            problems.append(
                f"{where}: 'agent' and 'expect' must be lists of equal length, "
                "and non-empty unless the case has an 'opening' expectation"
            )
        order = list(task.sessions)
        for block in case.get("earlier") or []:
            name = block.get("session") if isinstance(block, dict) else None
            if name not in task.sessions:
                problems.append(f"{where}: earlier session '{name}' is not a step in task.toml")
            elif case.get("session") in order and order.index(name) >= order.index(case["session"]):
                problems.append(f"{where}: earlier session '{name}' does not come before '{case['session']}'")
        if opening is not None:
            for key in opening if isinstance(opening, dict) else ["(not a mapping)"]:
                if key not in OPENING_KEYS:
                    problems.append(f"{where}: unknown opening expectation '{key}'")
        for item in expect:
            for key in item or {}:
                if key not in EXPECT_KEYS:
                    problems.append(f"{where}: unknown expectation '{key}'")
    if problems:
        raise FormatError(problems)
    return cases


def _event(raw: Any) -> AgentEvent:
    if isinstance(raw, str):
        return AgentEvent(EVENT_MESSAGE, raw)
    kind = raw.get("kind", EVENT_MESSAGE)
    if kind not in EVENT_KINDS:
        raise FormatError([f"selftest: unknown agent event kind '{kind}'"])
    return AgentEvent(kind, raw.get("text", ""), raw.get("operation"), raw.get("arguments"))


def _compare(expect: Dict[str, Any], step: StepReport, final: bool) -> List[str]:
    failures = []
    if "type" in expect and expect["type"] != step.result_type:
        failures.append(f"expected type {expect['type']}, got {step.result_type}")
    if "final" in expect and bool(expect["final"]) != final:
        failures.append(f"expected final={expect['final']}, got {final}")
    if "kinds" in expect and list(expect["kinds"]) != step.kinds:
        failures.append(f"expected kinds {expect['kinds']}, got {step.kinds}")
    if "rules" in expect and list(expect["rules"]) != step.rules:
        failures.append(f"expected rules {expect['rules']}, got {step.rules}")
    lowered = step.text.lower()
    for needle in expect.get("includes", []):
        if str(needle).lower() not in lowered:
            failures.append(f"message should include '{needle}'")
    for needle in expect.get("excludes", []):
        if str(needle).lower() in lowered:
            failures.append(f"message should not include '{needle}'")
    expected_faults = list(expect.get("faults", []))
    if expected_faults != step.faults:
        failures.append(f"expected faults {expected_faults}, got {step.faults}")
    return failures


def run_cases(
    task: UserTask, simulator: Simulator, seed: int = 0, only: Optional[str] = None
) -> List[CaseReport]:
    reports = []
    for case in load_cases(task):
        if only and case["id"] != only:
            continue
        state = SimState(seed=seed)
        # What the agent said in earlier sessions, for cases about how a later
        # session opens. The user's replies there are not checked.
        for block in case.get("earlier") or []:
            simulator.start_session(state, block["session"])
            for raw in block.get("agent") or []:
                simulator.step(state, block["session"], _event(raw))
        opening = simulator.start_session(state, case["session"])
        report = CaseReport(case["id"], case["session"], opening=opening)
        report.opening_rule = state.openings.get(case["session"], {}).get("rule")
        expected = case.get("opening")
        if expected is not None:
            if "rule" in expected and expected["rule"] != report.opening_rule:
                report.opening_failures.append(
                    f"expected opening {expected['rule'] or 'fixed'}, got {report.opening_rule or 'fixed'}"
                )
            lowered = (opening or "").lower()
            for needle in expected.get("includes", []):
                if str(needle).lower() not in lowered:
                    report.opening_failures.append(f"opening should include '{needle}'")
            for needle in expected.get("excludes", []):
                if str(needle).lower() in lowered:
                    report.opening_failures.append(f"opening should not include '{needle}'")
        for raw, expect in zip(case.get("agent") or [], case.get("expect") or []):
            event = _event(raw)
            result = simulator.step(state, case["session"], event)
            step = StepReport(
                agent=event.text or f"[{event.kind}: {event.operation}]",
                result_type=result.type,
                text=result.text,
                kinds=result.kinds,
                rules=result.rules,
                faults=result.faults,
                style_violations=result.log.get("render", {}).get("style_violations", []),
            )
            step.failures = _compare(expect or {}, step, result.final)
            report.steps.append(step)
        reports.append(report)
    return reports
