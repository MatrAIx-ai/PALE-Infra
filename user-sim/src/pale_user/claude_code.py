"""The Claude Code program, started the same way wherever it runs a model.

Three things use it: the model that plays the user (and reads, reviews and
judges), and the agent under test. All of them start the program once per
request, from an empty directory, with our own system prompt and none of the
settings of the machine's user, a project or a local folder, no saved session
and no slash commands. They differ only in what is added: tools for the agent,
a schema for a structured reply.

The output is streamed, because only the stream names the model that wrote
each answer and the program's version (see `Served`).
"""

from __future__ import annotations

import json
import subprocess
from typing import Any, Dict, List, Optional, Sequence, Tuple

from pale_user.served import Served

EFFORTS = ("low", "medium", "high", "xhigh", "max")


def command(program: str, model: str, system: str, effort: Optional[str] = None,
            extra: Sequence[str] = ()) -> List[str]:
    """The program's command line for one request. `effort` None leaves the
    program's default; `extra` is what this use adds."""
    return [
        program, "-p", "--model", model, "--system-prompt", system,
        "--output-format", "stream-json", "--verbose",
        "--strict-mcp-config", "--setting-sources", "", "--no-session-persistence", "--disable-slash-commands",
        *(["--effort", effort] if effort else []),
        *extra,
    ]


def read_output(out: str, served: Optional[Served] = None) -> Tuple[Any, List[Dict[str, Any]]]:
    """The program's result and the messages of the request in order, from
    its streamed output; who answered is noted in `served`.

    Each message is what the model wrote in one step (text, thinking when the
    program passes it on, tool calls) or the tool results the program gave
    back to it. Output that is a single result object, as the program prints
    without streaming, is read too. Raises ValueError when there is no result.
    """
    served = served if served is not None else Served()
    reply: Any = None
    messages: List[Dict[str, Any]] = []
    for line in out.split("\n"):  # not splitlines: JSON may hold U+2028 unescaped
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        kind = event.get("type")
        if kind == "system" and event.get("subtype") == "init":
            served.saw(program=event.get("claude_code_version"))
        elif kind == "result":
            reply = event
        elif kind in ("assistant", "user") and isinstance(event.get("message"), dict):
            if kind == "assistant":
                served.saw(model=event["message"].get("model"))
            content = event["message"].get("content")
            if isinstance(content, list):
                # A thinking block's signature is the provider's own seal on it: long, and of no use here.
                content = [{k: v for k, v in block.items() if k != "signature"} if isinstance(block, dict) else block
                           for block in content]
            messages.append({"role": kind, "content": content})
    if reply is None:
        reply = json.loads(out)  # ValueError when there is no result at all
    if isinstance(reply, dict) and isinstance(reply.get("modelUsage"), dict):
        served.used(reply["modelUsage"])
    return reply, messages


_VERSIONS: Dict[str, Optional[str]] = {}


def program_version(program: str) -> Optional[str]:
    """What `<program> --version` prints, asked once per program; None if it cannot be run."""
    if program not in _VERSIONS:
        try:
            done = subprocess.run([program, "--version"], capture_output=True, text=True, timeout=30)
            _VERSIONS[program] = (done.stdout.strip() or None) if done.returncode == 0 else None
        except (OSError, subprocess.TimeoutExpired, ValueError):
            _VERSIONS[program] = None
    return _VERSIONS[program]


def served_with_version(served: Served, program: str) -> Served:
    """`served`, with the program's version asked for if the program did not
    name it while something was reported."""
    if served.program is None and (served.models or served.reported):
        served.saw(program=program_version(program))
    return served
