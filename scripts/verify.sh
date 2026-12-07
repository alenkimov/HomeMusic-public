#!/usr/bin/env bash
# Everything a change must pass, in one run; the last line is VERIFIED or NOT VERIFIED. The pre-push hook runs it
# (`.githooks/pre-push`; once per clone: git config core.hooksPath .githooks).
#
#   scripts/verify.sh
#
# Each step runs even when one before it failed, so one run shows all that is wrong. A failed step prints the end of
# its output: what it says is to be fixed at its cause, not silenced (no noqa / type: ignore / oxlint-disable, no
# raised baseline in scripts/strict-baseline.json, no test changed to pass).
set -uo pipefail
cd "$(dirname "$0")/.."

LOG=$(mktemp -d)
trap 'rm -rf "$LOG"' EXIT
FAILED=()

step() {
  local name=$1
  shift
  printf '%-22s' "$name"
  if "$@" >"$LOG/$name.log" 2>&1; then
    echo ok
  else
    echo FAILED
    tail -n 40 "$LOG/$name.log" | sed 's/^/    /'
    FAILED+=("$name")
  fi
}

hub_tests() { scripts/dev.sh test -q -p no:warnings; }
embedder_tests() { (cd embedder && { [[ "$(uname -s)" != Linux* && -d .venv ]] || uv sync -q; } && uv run --no-sync pytest -q -n auto -p no:warnings); }
web_tests() { (cd web && npm test); }
web_build() { (cd web && npm run build); }
deptry_all() { (cd hub && uv run --no-sync deptry .) && (cd embedder && uv run --no-sync deptry .); }
vulture_all() {
  (cd hub && uv run --no-sync vulture app --min-confidence 80) && (cd embedder && uv run --no-sync vulture app --min-confidence 80)
}

step hub-tests hub_tests
step embedder-tests embedder_tests
step web-tests web_tests
step web-build web_build
step deptry deptry_all
step vulture vulture_all
step strict python3 scripts/strict.py

if ((${#FAILED[@]})); then
  echo "Failed: ${FAILED[*]}. Fix the cause; do not silence the tool, raise the baseline or bend a test."
  echo "NOT VERIFIED"
  exit 1
fi
echo VERIFIED
