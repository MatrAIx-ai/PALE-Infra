#!/bin/sh
# Installs nanobot for baselines/nanobot/harness.py: an environment of its own,
# .venv, in this folder or the one given, with the version requirements.txt names.
#
#     baselines/nanobot/install.sh [FOLDER]
#
# It needs Python 3.11 or later: PALE_PYTHON names one when `python3` is older.
set -eu
here="$(cd "$(dirname "$0")" && pwd)"
target="${1:-$here}"
python="${PALE_PYTHON:-python3}"
"$python" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' \
  || { echo "nanobot needs Python 3.11 or later, and $python is older: set PALE_PYTHON" >&2; exit 1; }
mkdir -p "$target"
"$python" -m venv "$target/.venv"
"$target/.venv/bin/python" -m pip install --quiet --disable-pip-version-check -r "$here/requirements.txt"
echo "nanobot $("$target/.venv/bin/python" -c 'import nanobot; print(nanobot.__version__)') is in $target/.venv"
