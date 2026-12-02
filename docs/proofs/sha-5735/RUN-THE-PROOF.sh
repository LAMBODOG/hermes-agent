#!/usr/bin/env bash
# SHA-5735 — run the whole proof from scratch.
#
#   0/1 : candidate.patch applies cleanly to a pristine origin/main worktree
#   GREEN: the fairness tests against the patched branch worktree
#   RED  : the SAME test file against that pristine origin/main worktree
#   PROOF: dispatch ordering + `kanban stats` on a COPY of the live board
#          (the live board is never opened for writing; the script asserts the
#          connection's file == the copy before it writes a row)
#
# Usage:  ./RUN-THE-PROOF.sh [branch-worktree] [python-with-pytest] [red-worktree]
# Defaults: ~/Projects/sha5735-rework and the main-baseline venv python.
set -u

WT="${1:-$HOME/Projects/sha5735-rework}"
PY="${2:-$HOME/Projects/hermes-agent-main-baseline/.venv/bin/python}"
RED_WT="${3:-$HOME/Projects/sha5735-red}"
HERE="$(cd "$(dirname "$0")" && pwd)"
TEST=tests/hermes_cli/test_kanban_dispatch_review_fairness.py
fail=0

echo "== 0. pristine origin/main worktree =="
if [ ! -e "$RED_WT/.git" ]; then
  git -C "$WT" worktree add "$RED_WT" origin/main >/dev/null 2>&1 || fail=1
fi
git -C "$RED_WT" fetch -q origin main 2>/dev/null
git -C "$RED_WT" checkout -q --detach origin/main 2>/dev/null || fail=1
# the probe copies the test file in; drop only that untracked path so the
# patch check below sees a clean tree
if [ -n "$(git -C "$RED_WT" ls-files --others --exclude-standard -- "$TEST")" ]; then
  git -C "$RED_WT" clean -fdq -- "$TEST"
fi
echo "   $(git -C "$RED_WT" rev-parse --short HEAD) (origin/main)"

echo
echo "== 1. candidate.patch applies to origin/main =="
if git -C "$RED_WT" apply --check "$HERE/candidate.patch" 2>/dev/null; then
  echo "   apply --check: OK"
else
  echo "   apply --check: FAILED"; fail=1
fi

echo
echo "== 2. GREEN: patched branch =="
( cd "$WT" && "$PY" -m pytest "$TEST" tests/hermes_cli/test_kanban_host_cap.py -q 2>&1 | tail -2 )

echo
echo "== 3. RED: unpatched origin/main, same tests =="
cp "$WT/$TEST" "$RED_WT/$TEST"
( cd "$RED_WT" && "$PY" -m pytest "$TEST" -q 2>&1 | grep -E 'AssertionError: |^[0-9]+ failed| passed' | tail -6 )

echo
echo "== 4. PROOF: live-board COPY — dispatch ordering + stats =="
( cd "$HERE" && SHA5735_REPO="$WT" "$PY" proof_review_fairness.py 2>&1 \
    | grep -v -e 'yaml' -e 'phone-harness' )

echo
if [ "$fail" -ne 0 ]; then
  echo "BUNDLE CHECK: FAIL"
  exit 1
fi
echo "BUNDLE CHECK: OK (compare the RED and GREEN counts above)"
