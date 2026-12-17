"""setup.sh, where it can go wrong before it fetches anything."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SETUP = Path(__file__).resolve().parents[2] / "setup.sh"


def script(path, text):
    path.write_text("#!/bin/sh\n" + text, encoding="utf-8")
    path.chmod(0o755)
    return str(path)


@pytest.fixture
def setup(tmp_path):
    """Runs a copy of setup.sh in a folder of its own, with a Node that is new
    enough and a Python whose `-m venv` fails as Debian's does without the
    package python3-venv: the environment is there, without pip."""
    shutil.copy(SETUP, tmp_path / "setup.sh")
    node = script(tmp_path / "node", "echo 22\n")
    python = script(tmp_path / "python", f"""\
if [ "$1 $2" = "-m venv" ]; then
  "{sys.executable}" -m venv --without-pip "$3"
  echo "ensurepip is not available"
  exit 1
fi
exec "{sys.executable}" "$@"
""")

    def run():
        return subprocess.run(["sh", str(tmp_path / "setup.sh")], capture_output=True, text=True,
                              env={**os.environ, "PALE_NODE": node, "PALE_PYTHON": python})
    return run


def test_a_python_without_venv_leaves_nothing_behind(setup, tmp_path):
    for _ in range(2):  # the second run says the same, and not that pip is missing
        done = setup()
        assert done.returncode == 1
        assert "install the package python3-venv" in done.stderr
        assert not (tmp_path / ".venv").exists()


def test_an_environment_without_pip_is_named(setup, tmp_path):
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(tmp_path / ".venv")], check=True)
    done = setup()
    assert done.returncode == 1
    assert ".venv has no pip. Remove it and run this again." in done.stderr
    assert (tmp_path / ".venv").exists()  # it may be someone's own: named, not removed
