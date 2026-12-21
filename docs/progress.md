# Progress log

## P0-01 Scaffold repo — 2026-12-21
**Plan:**
- git init, branch `feat/P0-01-scaffold`; set up a Python 3.12 uv workspace (`package = false`, members added as services appear).
- ruff (format + check, docstrings required for public functions), mypy strict, pytest + hypothesis + pytest-asyncio.
- Makefile with all standard targets from CLAUDE.md §3; unimplemented targets print `TODO` with the task id; `make help` lists them automatically.
- Directory tree per PROJECT §11 (`.gitkeep` for empty directories), `.gitignore`, `.env.example`.
- pre-commit: ruff, gitleaks (system install), file-hygiene hooks; `scripts/verify-secret-block.sh` proves that a commit with a fake secret is blocked.
- Repo contract tests: `make help` lists all targets, TODO targets exit 0, `.env` is ignored, gitleaks catches a fake secret.
- Docs: ADR 0001, `docs/limitations.md`, `versions.md` (skeleton), `docs/development.md`; GitHub Actions runs `make lint typecheck test` + gitleaks.

**Result:**
- `make lint typecheck test` green (19 tests), including on a clean clone.
- A commit with a fake AWS key is blocked by gitleaks.
- Makefile has all 14 standard targets; unimplemented targets print `TODO` with the task id.
- CI passes `actionlint`; git history has no leaks.

**Evidence:** docs/evidence/P0-01/

**Notes / tech debt:**
- CI hasn't run for real because there is no GitHub remote yet (limitations L1).
- The upstream `gitleaks-system` hook lacks `pass_filenames: false`; overridden.
- The uv workspace currently has `members = []`; members are added when the first service is created (P1-04).
