#!/usr/bin/env bash
# One-time setup. Safe to run again: it skips anything already done.
# Usage: ./setup.sh
set -euo pipefail
cd "$(dirname "$0")"

say() { printf '\n==> %s\n' "$*"; }
fail() { printf '\nSETUP FAILED: %s\n' "$*" >&2; exit 1; }

say "Checking Python"
PY=""
for c in python3 python; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)'; then
    PY="$c"; break
  fi
done
[ -n "$PY" ] || fail "Python 3.9+ is required. On a Mac: 'brew install python' (or download it from python.org)."
"$PY" --version

if [ ! -x .venv/bin/python ]; then
  say "Creating virtual environment (.venv)"
  "$PY" -m venv .venv || fail "could not create .venv"
fi

say "Installing Python packages"
.venv/bin/python -m pip install --quiet --upgrade pip
.venv/bin/python -m pip install --quiet -r requirements.txt

say "Installing the Chromium browser for Playwright (first time takes a minute)"
.venv/bin/python -m playwright install chromium

if [ ! -f config.local.json ]; then
  say "Creating config.local.json (your personal settings, not committed)"
  SEED=$(.venv/bin/python -c 'import random; print(random.randint(1000, 999999))')
  cat > config.local.json <<EOF
{
  "_note": "Personal overrides for config.json. Not committed to git. routine_seed gives you your own spread of workout days.",
  "routine_seed": $SEED
}
EOF
fi

mkdir -p state logs
.venv/bin/python wellable.py --help >/dev/null || fail "wellable.py did not start"

printf '\nSETUP OK\n'
echo "Next: .venv/bin/python wellable.py login   (a browser opens; sign in to Wellable with your email and password)"
