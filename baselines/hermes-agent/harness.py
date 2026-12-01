#!/usr/bin/env python3
"""A baseline agent harness: Hermes Agent (https://github.com/NousResearch/hermes-agent),
taking the turns of a run through `--agent exec:` (docs/agent-interface.md).

    pale-run run <task> --memory own --agent "exec:python3 baselines/hermes-agent/harness.py --model gpt-5-mini"

Hermes is used as its guide to using it as a Python library describes
(`AIAgent`, in its own process): the agent's loop, its system prompt and, with
`--memory own`, its memory. Its command line is not used: at the version
pinned here a `hermes chat` starts a gateway that stays in the background and
registers it with the system's service manager, which a run must not leave
behind.

This file runs with any Python. It prepares Hermes's home for the turn and
starts inside.py with Hermes's own interpreter, as Hermes's launcher starts
it. baselines/turns.py has the rules every baseline of this kind keeps;
inside.py is Hermes's part of them.

Hermes keeps what it installed and what it remembers in one folder, its home.
Here the home is the run's (PALE_AGENT_STATE) or, without `--memory own`, the
turn's; the installed part is linked into it for the time of the turn and the
links are removed again, so that the record holds what Hermes kept and no
path of this machine.

Needs Hermes installed by baselines/hermes-agent/install.sh, below this
folder or, when PALE_HERMES names another, there.
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import turns  # noqa: E402  baselines/turns.py

BASE = Path(os.environ.get("PALE_HERMES") or HERE)  # where install.sh put Hermes
SOURCE = BASE / "src"  # the checkout, at the commit install.sh names
INSTALLED = BASE / "home" / ".hermes"  # what Hermes's installer prepared: its interpreter and its dependencies
LINKED = ("installs", "tools")
# What Hermes's launcher does before it runs Hermes, and then this harness's inside.py in its place.
BOOT = ("import sys, runpy; sys.path.insert(0, {source!r}); sys._hermes_pin_default_home = True; "
        "import hermes_bootstrap; sys.argv = sys.argv[1:]; runpy.run_path(sys.argv[0], run_name='__main__')")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--model", required=True, help="the model's name as its API takes it")
    args = parser.parse_args()
    text = sys.stdin.read()
    turn = json.loads(text)
    pythons = sorted(glob.glob(str(INSTALLED / "tools" / "python-*" / "bin" / "python3")))
    if not pythons or not SOURCE.is_dir():
        print(f"hermes-agent: not installed in {BASE}; run baselines/hermes-agent/install.sh", file=sys.stderr)
        return 2
    home = turns.home(turn, "hermes")
    links = [home / name for name in LINKED]
    try:
        for link in links:
            if link.is_symlink():
                link.unlink()  # left by a start that was cut off
            if not link.exists():
                link.symlink_to(INSTALLED / link.name)
        done = subprocess.run([pythons[-1], "-I", "-c", BOOT.format(source=str(SOURCE)), str(HERE / "inside.py"),
                               "--model", args.model], input=text, text=True,
                              env={**os.environ, "HERMES_HOME": str(home), "HOME": str(home), "PALE_HERMES": str(BASE)})
        return done.returncode
    finally:
        for link in links:
            if link.is_symlink():
                link.unlink()


if __name__ == "__main__":
    sys.exit(main())
