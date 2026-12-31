"""Whose failure it was.

A run that fails says so with a fault (`run.json` `faults`), a short code such
as `s2:agent_error`. The code says what gave way, not whose it was: the agent's
turn fails the same way when its program breaks and when its model's server is
down. This module names the side, for each failure of a run and of its grade:

    environment  an App, an event, a time barrier, the screen: the task's world
    agent        the agent's own program, or what its model gave it
    gateway      a model's server: no answer, a busy or broken server, a refused
                 key or account. Whose model it was is in `what`
    user         the simulated user's own checks
    verifier     the grade: the task's grader, the judge, the check of the record
    runner       this program

`failures` in `run.json` and in `grade.json` are lists of
`{"session", "source", "code", "what", "detail", "see"}`. The side is read from
what the failure itself says (a status the server gave, the words of the
error), so a failure that says nothing of a server is the agent's.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional

ENVIRONMENT, AGENT, GATEWAY, USER, VERIFIER, RUNNER = "environment", "agent", "gateway", "user", "verifier", "runner"
SOURCES = (ENVIRONMENT, AGENT, GATEWAY, USER, VERIFIER, RUNNER)

# What an error says when a server was the cause: the words this repository's own model calls use
# (pale_user.llm), and those of the HTTP statuses a program's output quotes.
_SERVER = re.compile(
    r"model API|embedding API|the API failed|URLError|could not reach|rate.?limit|overloaded|api ?(connection ?)?error"
    r"|\b(status|http|code|error)[ :=]*(40[1-38]|429|5\d\d)\b|connection (error|reset|refused|aborted)"
    r"|ECONNREFUSED|ECONNRESET|ETIMEDOUT|ENOTFOUND|EAI_AGAIN|(service|temporarily) unavailable|bad gateway|gateway time-?out|internal server error"
    r"|invalid (api[ _-]?)?(key|token)|incorrect api key|unauthori[sz]ed|quota|billing|insufficient (credit|balance)",
    re.IGNORECASE)

_MODEL_OF = {"agent": "the agent's model", "user": "the simulated user's model", "memory": "the memory's model",
             "judge": "the judge's model"}


def from_server(error: Any) -> bool:
    """Whether a failure names a model's server as its cause: the status the
    server gave (an LLMError's), or the words of the error."""
    return getattr(error, "status", None) is not None or bool(_SERVER.search(str(error)))


def entry(source: str, code: str, what: str, detail: str = "", session: Optional[str] = None,
          see: str = "") -> Dict[str, Any]:
    return {"session": session, "source": source, "code": code, "what": what,
            **({"detail": detail[-400:]} if detail else {}), **({"see": see} if see else {})}


def server(whose: str, code: str, detail: str = "", session: Optional[str] = None, see: str = "") -> Dict[str, Any]:
    """A model's server did not serve `whose` model (agent, user, memory, judge)."""
    return entry(GATEWAY, code, f"{_MODEL_OF[whose]} was not served: its server did not answer, or refused",
                 detail, session, see)


def of_fault(fault: str, detail: str = "") -> Dict[str, Any]:
    """The failure a fault of `run.json` stands for (`s2:agent_error`,
    `memory:memory_model_error: ...`, `runner_error`). `detail`: what the
    failure said, when it is known. Used where a session did not say more
    itself, and for a record made before `failures` was written."""
    # Two faults are the run's and name no session; every other is `<session>:<code>`.
    whole = fault.startswith(("agent_state_not_kept", "runner_error")) or ":" not in fault
    session, _, code = ("", "", fault) if whole else fault.partition(":")
    session = session or None
    if session == "memory":
        text = code + (f"; {detail}" if detail else "")
        if code.startswith("after_session_error"):
            return entry(AGENT, "memory", "the agent's own program failed when it was started to remember", text,
                         see="memory.jsonl")
        return server("memory", "memory", text, see="memory.jsonl")
    if code.startswith("app_connection"):
        app = code.partition(":")[2]
        return entry(ENVIRONMENT, code, f"the connection to the App {app} was lost in the middle of a call", detail,
                     session, "infra.jsonl")
    if code == "world_error":
        return entry(ENVIRONMENT, code, "the task's world failed: an App did not load, or an event, a published "
                     "message or a time barrier was refused", detail, session, "infra.jsonl")
    if code == "agent_account":
        return server("agent", code, detail, session, "turns.jsonl")
    if code == "agent_format":
        return entry(AGENT, code, "the agent's model answered, but never with a step in the form the loop asks",
                     detail, session, "turns.jsonl")
    if code == "agent_error":
        if from_server(detail):
            return server("agent", code, detail, session, "turns.jsonl")
        return entry(AGENT, code, "the agent's program failed in its turn", detail, session, "turns.jsonl")
    if code.startswith("agent_state_not_kept"):
        return entry(AGENT, "agent_state_not_kept", "the files the agent's program kept could not be put in the "
                     "record", code.partition(": ")[2], session)
    if code.startswith("user:"):
        check = code.partition(":")[2]
        if check.endswith("_fallback"):
            return entry(USER, code, "the simulated user's model gave no usable answer, and a stock answer was "
                         "said in its place", detail, session, "user.jsonl")
        if check.startswith("leak:"):
            return entry(USER, code, f"the simulated user said a fact it was not asked for ({check[5:]})", detail,
                         session, "user.jsonl")
        return entry(USER, code, "the simulated user failed one of its own checks", detail, session, "user.jsonl")
    if code == "runner_error":
        return entry(RUNNER, code, "the runner itself broke; please report it", detail, session)
    return entry(RUNNER, code, "a failure this version does not know by name", detail, session)


def of_run(summary: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The failures of a run, from its `run.json`: as written there, or, for a
    record made before they were written, read from its faults and `problem`."""
    if isinstance(summary.get("failures"), list):
        return list(summary["failures"])
    faults = list(summary.get("faults") or [])
    problem = str(summary.get("problem") or "")
    out = [of_fault(fault, problem) for fault in faults]
    if not out and summary.get("status") in ("stopped", "failed"):
        out.append(entry(ENVIRONMENT if summary["status"] == "stopped" else RUNNER, summary["status"],
                         "the run did not complete", problem))
    return out


def lines(failures: Iterable[Dict[str, Any]]) -> List[str]:
    """One line a failure, as `run` and `grade` print it."""
    out = []
    for one in failures:
        where = f"in {one['session']}, " if one.get("session") else ""
        out.append(f"  [{one['source']}] {where}{one['what']} ({one['code']})"
                   + (f": {one['detail']}" if one.get("detail") else "")
                   + (f"  -> {one['see']}" if one.get("see") else ""))
    return out


def sources(failures: Iterable[Dict[str, Any]]) -> List[str]:
    """The sides that failed, each once, in the order of SOURCES."""
    found = {one.get("source") for one in failures}
    return [source for source in SOURCES if source in found]
