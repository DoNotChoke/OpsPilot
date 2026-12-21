# Evidence P0-01 — Repo scaffold (2026-12-21)

Environment: macOS arm64, uv 0.13.13, Python 3.12.16, gitleaks 8.30.1, actionlint 1.7.12, pre-commit 4.3.0.

## 1. `make lint typecheck test` green
```text
$ make lint typecheck test
12 files already formatted
All checks passed!
Success: no issues found in 2 source files
19 passed in 0.65s
```
Rerun on a clean `git clone` with `uv sync --locked` (simulating CI): identical result, 19 passed.

## 2. pre-commit blocks a fake secret
`scripts/verify-secret-block.sh` creates a temporary git worktree, generates a fake AWS key at runtime, then tries `git commit`:
```text
$ scripts/verify-secret-block.sh
Detect hardcoded secrets.................................................Failed
RuleID:      aws-access-token
File:        leak.txt
WRN leaks found: 1
OK: gitleaks blocked the commit containing a fake secret
```
Automated test: `tests/test_secret_scan.py` (hook blocks an AWS key, lets a clean file through). This test found that the upstream `gitleaks-system` hook lacks `pass_filenames: false`, and the repo overrides it to fix that.

## 3. Hooks and CI
```text
$ uv run pre-commit run --all-files   → all Passed
$ actionlint                          → OK
$ gitleaks git --redact               → no leaks found
```

## 4. Unimplemented targets print TODO
```text
$ make chaos SCENARIO=S01
TODO: chaos SCENARIO=S01 not implemented yet (task P1-08)
```
