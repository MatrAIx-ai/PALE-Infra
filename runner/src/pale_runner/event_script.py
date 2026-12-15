"""Events a task's own script makes from where the Apps stand.

A condition on an event (`only_if`, `unless`) is about a call the agent made.
Some events depend instead on what an App holds when their time comes: the
attendance records that follow from the roster the agent saved in Files, a
credit that posts for the amount the dispute was filed with. No one call says
that; the state does. For these a task names a script of its own in the
timeline (`event_script: world.cjs`, a file under `context/`), and the runner
asks it before every session which events are due.

The contract is the one the public project's `harbor-steps` adapter proposed
for the same need (its pull request #322), so that one script serves a task
in both: a CommonJS module that exports one function, given

    { session, previous, start, apps, chat, delivered, fixed }

and returning a list of `{ id, app, event }`, where `event` is the argument
of `env.apply_event`. `apps` is each App's whole snapshot as Core holds it
(`pale-run state` writes the same), `chat` what the user and the agent said,
`delivered` the events applied so far, `fixed` the timeline's own events due
by this session.

The exported function may carry a second one, `opens`, for the sessions the
timeline marks `optional: true`. It is asked once about each, when the
session's turn comes and before its events are, whether the session is held:

    module.exports.opens = ({ session, previous, next, start, apps, chat, delivered }) => ...

`null` (or `false`, or nothing) leaves it out; `true` holds it as the timeline
has it; a time holds it then; `{ at, opening }`, either left out, gives it
another time or another opening. `next` is the session the timeline has after
it. This is the second function of the adapter's contract too (its pull
request #362), where an optional session has no time in the timeline; here it
has one, which stands unless the script gives another.

The script is the task's code and is run as such: in a process of its own,
in an empty folder, with none of the runner's environment (no key reaches
it), for ten seconds at most. That bounds its time and keeps it apart from
the runner; it is not a sandbox. It must decide from its input alone, so
that the same run gives the same events.

Not here: a script asked during a session. Inside a session the agent's own
calls set off `reactions`, which name the call they answer (reactions.py).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from pale_runner.world import WorldError, find_node, instant

KEY = "event_script"
TIME_LIMIT = 10  # seconds
MAX_BYTES = 16 * 1024 * 1024
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")

# The script's answer goes to a file, so that what it prints corrupts nothing.
_CHILD = """
const fs = require('node:fs');
(async () => {
  const { source, input, opens } = JSON.parse(fs.readFileSync(0, 'utf8'));
  const m = { exports: {} };
  new Function('module', 'exports', 'require', source)(m, m.exports, require);
  if (typeof m.exports !== 'function') throw new Error('the event script must export one function');
  if (opens && typeof m.exports.opens !== 'function')
    throw new Error('a session is `optional: true`, and the event script exports no function `opens` to ask about it');
  const r = await (opens ? m.exports.opens : m.exports)(input);
  fs.writeFileSync(process.argv[1], JSON.stringify(r === undefined ? null : r));
})().catch((e) => { console.error(String(e && e.message || e)); process.exitCode = 1; });
"""


class EventScriptError(WorldError):
    """The task's event script failed, or returned what cannot be applied. The
    run stops: it is a defect of the task, and nothing the agent did."""


@dataclass(frozen=True)
class EventScript:
    name: str  # as the timeline names it, under context/
    source: str

    def events(self, given: Dict[str, Any], apps: Sequence[str], used: Sequence[str],
               not_before: Optional[str] = None) -> List[Dict[str, Any]]:
        """Ask the script and check its answer. `used` are the ids taken on
        the timeline so far; `not_before` is where the Apps' clocks stand
        when the agent let time pass in the session before."""
        returned = _ask(self, given)
        if not isinstance(returned, list):
            raise EventScriptError(f"{self.name}: must return a list of events")
        taken = set(used)
        after = instant(given["previous"]["at"]) if given.get("previous") else None
        start, until = instant(given["start"]), instant(given["session"]["at"])
        clock = instant(not_before) if not_before else None
        out: List[Dict[str, Any]] = []
        for item in returned:
            ident = item.get("id") if isinstance(item, dict) else None
            where = f"{self.name}: event {ident!r}"
            if not isinstance(ident, str) or not _ID.match(ident):
                raise EventScriptError(f"{where}: 'id' is a short name of letters, digits, '.', '_' and '-'")
            if item.get("app") not in apps:
                raise EventScriptError(f"{where}: '{item.get('app')}' is not an App of the task")
            event = item.get("event")
            if not isinstance(event, dict):
                raise EventScriptError(f"{where}: 'event' is the argument of env.apply_event, a mapping")
            # The id of the event in the App is the script's `id` unless the event names its own.
            event = {"event_id": ident, **event}
            if not isinstance(event.get("operation"), str) or not isinstance(event.get("payload"), dict):
                raise EventScriptError(f"{where}: 'event' needs an 'operation' (text) and a 'payload' (a mapping)")
            for name in {ident, event["event_id"]}:
                if not isinstance(name, str) or name in taken:
                    raise EventScriptError(f"{where}: the id '{name}' was used before")
            taken.update({ident, event["event_id"]})
            try:
                at = instant(event.get("at"))
            except (TypeError, ValueError, WorldError):
                raise EventScriptError(f"{where}: 'event.at' is a time with a UTC offset") from None
            early = at <= after if after is not None else at < start
            if early or at > until:
                raise EventScriptError(f"{where}: {event['at']} is outside the time between the sessions")
            if clock is not None and at < clock:
                raise EventScriptError(f"{where}: {event['at']} is before {not_before}, where the session before ended")
            out.append({"id": ident, "app": item["app"], "event": event})
        return out


    def opens(self, given: Dict[str, Any]) -> Optional[Dict[str, str]]:
        """Ask whether an optional session is held, and check the answer.
        None: it is not. Else what it is given: `at`, `opening`, or neither."""
        answer = _ask(self, given, opens=True)
        name = given["session"]["id"]
        where = f"{self.name}: opens, asked about '{name}'"
        if answer is None or answer is False:
            return None
        if answer is True:
            return {}
        if isinstance(answer, str):
            answer = {"at": answer}
        if not isinstance(answer, dict) or set(answer) - {"at", "opening"}:
            raise EventScriptError(f"{where}: returns null, true, a time, or {{ at, opening }}")
        out = {key: value for key, value in answer.items() if value is not None}
        if "opening" in out and (not isinstance(out["opening"], str) or not out["opening"].strip()):
            raise EventScriptError(f"{where}: 'opening' is a text, and not empty")
        if "at" in out:
            try:
                at = instant(out["at"])
            except (TypeError, ValueError, AttributeError, WorldError):
                raise EventScriptError(f"{where}: {out['at']!r} is not a time with a UTC offset") from None
            before, after = given.get("previous"), given.get("next")
            if before and at <= instant(before["at"]) or after and at > instant(after["at"]):
                raise EventScriptError(f"{where}: {out['at']} is not between the session before it and the one after it")
        return out


def _ask(script: EventScript, given: Dict[str, Any], opens: bool = False) -> Any:
    with tempfile.TemporaryDirectory(prefix="pale-event-script-") as folder:
        answer = Path(folder) / "answer.json"
        try:
            done = subprocess.run(
                [find_node(), "-e", _CHILD, str(answer)], input=json.dumps({"source": script.source, "input": given, "opens": opens}),
                capture_output=True, text=True, timeout=TIME_LIMIT, cwd=folder,
                env={"PATH": os.environ.get("PATH", "")})
        except subprocess.TimeoutExpired:
            raise EventScriptError(f"{script.name}: did not finish in {TIME_LIMIT} seconds") from None
        if done.returncode:
            said = " | ".join((done.stderr or "").strip().splitlines()[-6:]) or f"exit {done.returncode}"
            raise EventScriptError(f"{script.name}: failed: {said}")
        try:
            if answer.stat().st_size > MAX_BYTES:
                raise EventScriptError(f"{script.name}: returned more than {MAX_BYTES} bytes")
            return json.loads(answer.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise EventScriptError(f"{script.name}: returned nothing readable") from None


def read_event_script(root: Any, named: Any, where: str, problems: List[str]) -> Optional[EventScript]:
    """The script the timeline names, read whole: a run uses the file as it
    was when the task was loaded."""
    if named is None:
        return None
    context = (Path(root) / "context").resolve()
    if not isinstance(named, str) or not named.strip():
        problems.append(f"{where}: '{KEY}' names a file under context/")
        return None
    path = (context / named).resolve()
    if context not in path.parents:
        problems.append(f"{where}: '{KEY}' names a file under context/, not {named}")
        return None
    if path.suffix not in (".cjs", ".js"):
        problems.append(f"{where}: '{KEY}' is a CommonJS module (.cjs or .js), not {named}")
        return None
    try:
        return EventScript(name=named, source=path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        problems.append(f"{where}: '{KEY}': context/{named} cannot be read")
        return None
