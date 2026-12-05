#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# Every check a change must pass (BUILD.md 2.2), in one place. The GitHub workflow runs this
# same script, so a green run here means a green run there.
#
#   scripts/check.sh          all checks (pip-audit needs the network)
#   scripts/check.sh --fast   lint, format, types and the tests, without coverage or audits
#
# Run from anywhere; it works in the giving/ folder with the virtual environment in .venv
# (override with VENV=...). The tests need PostgreSQL: see docs/dev/setup.md.
set -euo pipefail

cd "$(dirname "$0")/.."
VENV="${VENV:-.venv}"
BIN="$VENV/bin"

step() { printf '\n== %s\n' "$*"; }

step "ruff check"
"$BIN/ruff" check .
step "ruff format --check"
"$BIN/ruff" format --check .
step "mypy --strict src"
"$BIN/mypy" --strict src

if [[ "${1:-}" == "--fast" ]]; then
  step "pytest -q"
  "$BIN/pytest" -q
  exit 0
fi

step "bandit -q -r src"
"$BIN/bandit" -q -r src
step "pip-audit"
"$BIN/pip-audit"
step "pytest --cov --cov-branch (fails under 100% overall)"
"$BIN/pytest" -q --cov --cov-branch --cov-report=term
step "coverage: core/ and db/ must be 100% line and branch on their own"
"$BIN/coverage" report --fail-under=100 --include='src/giving/core/*,src/giving/db/*'
printf '\nAll checks passed.\n'
