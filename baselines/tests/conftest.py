"""The tests of the baselines that wrap a whole agent. They are not part of the
runner's suite: each needs that agent installed in its own environment
(baselines/README.md), and is skipped where it is not.

    .venv/bin/python -m pytest baselines/tests -q
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for folder in ("runner/src", "user-sim/src", "runner/tests", "baselines/tests"):
    sys.path.insert(0, str(ROOT / folder))
