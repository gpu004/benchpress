#!/bin/sh
# The one gate. CI runs exactly this; run it before every commit.
#   scripts/check.sh          static checks + full test suite (+ TLC when java and TLA2TOOLS are set)
#   scripts/check.sh --fast   static checks + architecture tests only
set -eu
cd "$(dirname "$0")/.."

step() { printf '\n== %s\n' "$*"; }

step "ruff format"
uv run --locked ruff format --check .
step "ruff lint (includes layering bans)"
uv run --locked ruff check .
step "ty"
uv run --locked ty check
step "oxlint payload"
npm run -s lint
npm run -s check
step "architecture rules"
uv run --locked --group dev python -m unittest test_architecture

if [ "${1:-}" = "--fast" ]; then
  printf '\nfast checks passed\n'
  exit 0
fi

step "unit and regression tests"
uv run --locked --group dev python -m unittest
step "property tests"
uv run --locked --group dev python test_properties.py

if command -v java >/dev/null 2>&1 && java -version >/dev/null 2>&1 && [ -n "${TLA2TOOLS:-}" ]; then
  step "TLA+ models"
  models/check.sh "$TLA2TOOLS"
else
  printf '\n== TLA+ models skipped locally (needs java and TLA2TOOLS=/path/to/tla2tools.jar; CI runs them)\n'
fi
printf '\nall checks passed\n'
