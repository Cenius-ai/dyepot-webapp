#!/usr/bin/env bash
# Guided, non-interactive DyePot demo. Creates a throwaway journal, seeds it
# with a plausible season, and walks the three parts of the tool plus the
# optional passphrase gate. Safe to re-run: every run gets a fresh journal.
set -euo pipefail
cd "$(dirname "$0")"

PYTHON="${PYTHON:-python3}"
DEMO_HOME="$(mktemp -d)/dyepot-demo"
export DYEPOT_HOME="$DEMO_HOME"
export NO_COLOR=1

step() {
  printf '\n$ %s\n' "$*"
  "$@" </dev/null 2>&1
}

step_with_stdin() {
  local input="$1"
  shift
  printf '\n$ %s   (typed at the passphrase prompt)\n' "$*"
  printf '%s\n' "$input" | "$@"
}

fails() {
  printf '\n$ %s\n' "$*"
  set +e
  "$@" </dev/null 2>&1
  printf '[exit %d]\n' "$?"
  set -e
}

printf 'DyePot demo - journal at %s\n' "$DYEPOT_HOME"

step "$PYTHON" dyepot.py --version
step "$PYTHON" dyepot.py mordants
step "$PYTHON" dyepot.py mordants show tin
step "$PYTHON" dyepot.py mordants calc --mordant alum --fiber 100
step "$PYTHON" dyepot.py mordants calc --mordant iron --fiber 250 --strength heavy
step "$PYTHON" dyepot.py mordants calc --mordant tannin --fiber 250 --pct 8
step "$PYTHON" dyepot.py mordants add --code MYRO --name Myrobalan --wof 5:15 --default 10
step "$PYTHON" dyepot.py mordants edit ALUM --wof 1:6
step "$PYTHON" dyepot.py mordants reset
fails "$PYTHON" dyepot.py mordants calc --mordant chrome --fiber 100

step "$PYTHON" dyepot.py dyebaths
step "$PYTHON" dyepot.py dyebaths add --dye "madder root" --mordant ALUM --fiber 100 \
  --dyestuff 50 --exhaustion 62 --date 2025-09-14 --temp 90 --minutes 60 \
  --notes "River water, rinsed twice"
step "$PYTHON" dyepot.py dyebaths add --dye walnut --fiber 200 --exhaustion 40 --date 2025-08-02
step "$PYTHON" dyepot.py dyebaths add --dye "madder root" --mordant IRON --fiber 150 \
  --exhaustion 71 --date 2025-06-20 --notes "Saddened after bath"
step "$PYTHON" dyepot.py dyebaths
step "$PYTHON" dyepot.py dyebaths --dye madder --since 2025-06-01
step "$PYTHON" dyepot.py dyebaths show 1
step "$PYTHON" dyepot.py dyebaths edit 2 --exhaustion 44
step "$PYTHON" dyepot.py dyebaths delete 3 --yes

step "$PYTHON" dyepot.py harvests
step "$PYTHON" dyepot.py harvests species add Madder --latin "Rubia tinctorum"
step "$PYTHON" dyepot.py harvests species add Woad --latin "Isatis tinctoria"
step "$PYTHON" dyepot.py harvests add --species madder --part root --grams 250 \
  --date 2025-09-14 --plot "bed 3" --notes "Two-year roots"
step "$PYTHON" dyepot.py harvests add --species madder --part root --grams 260 \
  --date 2025-08-02 --plot "bed 3"
step "$PYTHON" dyepot.py harvests add --species madder --part leaf --grams 130 \
  --date 2025-06-20 --plot "bed 1"
step "$PYTHON" dyepot.py harvests add --species woad --part leaf --grams 80 --date 2025-07-02
step "$PYTHON" dyepot.py harvests
step "$PYTHON" dyepot.py harvests show madder
step "$PYTHON" dyepot.py harvests edit 1 --grams 200
fails "$PYTHON" dyepot.py harvests species delete madder --yes

step "$PYTHON" dyepot.py auth status
step "$PYTHON" dyepot.py auth set --passphrase "indigo-2025"
step_with_stdin "indigo-2025" "$PYTHON" dyepot.py mordants
fails "$PYTHON" dyepot.py dyebaths
step_with_stdin "indigo-2025" "$PYTHON" dyepot.py auth clear --yes
step "$PYTHON" dyepot.py auth status

printf '\nDemo complete. The throwaway journal is at %s\n' "$DYEPOT_HOME"
printf 'Delete it with: rm -rf %s\n' "$(dirname "$DEMO_HOME")"
