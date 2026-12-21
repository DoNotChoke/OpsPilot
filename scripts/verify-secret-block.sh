#!/usr/bin/env bash
# P0-01 acceptance: try committing a fake secret in a temporary worktree; expect pre-commit to block it.
set -euo pipefail

root=$(git rev-parse --show-toplevel)
tmp=$(mktemp -d)
wt="$tmp/wt"

# Clean up the temporary worktree whether the script succeeds or fails.
cleanup() {
  git -C "$root" worktree remove --force "$wt" >/dev/null 2>&1 || true
  rm -rf "$tmp"
}
trap cleanup EXIT

[ -x "$root/.git/hooks/pre-commit" ] || (cd "$root" && uv run pre-commit install >/dev/null)

git -C "$root" worktree add --detach -q "$wt" HEAD
cp "$root/.pre-commit-config.yaml" "$wt/"
key="AKIA$(set +o pipefail; LC_ALL=C tr -dc 'A-Z2-7' </dev/urandom | head -c 16)"
printf 'aws_access_key_id = %s\n' "$key" >"$wt/leak.txt"
git -C "$wt" add leak.txt .pre-commit-config.yaml

if out=$(git -C "$wt" commit -q -m "test: should be blocked" 2>&1); then
  echo "FAIL: commit containing a fake secret was NOT blocked"
  exit 1
fi
echo "$out" | grep -E 'Detect hardcoded secrets|leaks found|RuleID|File:'
if echo "$out" | grep -qi 'leaks found'; then
  echo "OK: gitleaks blocked the commit containing a fake secret"
else
  echo "FAIL: commit was blocked, but not by gitleaks"
  exit 1
fi
