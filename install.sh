#!/usr/bin/env bash
# DyePot setup: install, verify, exit. It never starts anything long-running,
# never touches /etc, and never needs sudo.
set -euo pipefail
cd "$(dirname "$0")"

PYTHON="${PYTHON:-python3}"

echo "== python"
"$PYTHON" --version

echo "== tooling"
# Best effort: a machine that is already set up must not fail here, and pip
# cannot reach an index offline. The dependency step below stays strict.
"$PYTHON" -m pip install --upgrade pip setuptools wheel \
  || echo "warning: could not refresh pip tooling; using what is installed"

echo "== dependencies"
"$PYTHON" -m pip install -r requirements.txt

echo "== dyepot console command"
"$PYTHON" -m pip install -e . --no-build-isolation

echo "== self check"
"$PYTHON" -c "import dyepot; print('import dyepot', dyepot.VERSION)"
"$PYTHON" dyepot.py --version

cat <<'DONE'

Setup complete. Nothing was started and no journal was written.

  Try it        python3 dyepot.py mordants
  Guided demo   bash demo.sh
  Tests         python3 -m pytest

Your journal is created (with the five seeded mordants) the first time you run
any command, at $DYEPOT_HOME/dyepot.json or ~/.dyepot/dyepot.json.
DONE
