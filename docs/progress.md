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
