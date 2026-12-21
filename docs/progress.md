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

## P0-02 Pin versions — 2026-12-21
**Plan:**
- Look up the latest stable release (as of 2026-12-21) of 24 components from official sources: GitHub releases, Helm repo `index.yaml`, OCI registries; record chart version + app version + source URL.
- kagent: also record the CRD apiVersion and the chart's OCI location. kind: confirm v0.33.0 is still the latest and pin its default node image.
- Write `scripts/check_arm64.py` (tests first, pure parse functions, no network calls in unit tests) that reads `scripts/arm64-images.txt` and calls `docker buildx imagetools inspect --raw`; add `make check-arm64`.
- Fill the arm64 column from the checker output; any row that isn't `yes` gets a remediation path and is added to `docs/limitations.md`.
- Notes for later tasks: Prometheus OTLP/remote-write receiver, which Tempo chart is still maintained, OTel Demo "minimal" values, ArgoCD `core-install.yaml`.
- Evidence in `docs/evidence/P0-02/`.

**Result:**
- `versions.md` has all 24 rows (chart, app, source, arm64, notes), plus notes a–d for P0-04/05/06. kind v0.33.0 is still the latest; pinned `kindest/node:v1.37.0@sha256:a1ed56cf…` (kind has no 1.38 node image yet).
- `make check-arm64` checked 87 images: 85 yes, 0 no, 2 unknown (MinIO). 23/24 components are arm64-native.
- kagent 1.1.0: CRD `api.kagent.dev/v1alpha3`, requires an external Postgres. The Grafana/Loki/Tempo charts moved to `grafana-community`.
- `make lint typecheck test` green (36 tests, 17 new tests for `check_arm64`).

**Evidence:** docs/evidence/P0-02/

**Notes / tech debt:**
- **Needs a user decision:** MinIO is discontinued (repo archived, no official image anymore). See limitations L2: SeaweedFS / Garage / RustFS / Chainguard MinIO; write an ADR once chosen.
- `tasks/todo.md` specifies `scripts/check-arm64.sh`, but it was written in Python (`scripts/check_arm64.py`) to get unit tests and mypy. Added `pythonpath`/`mypy_path = scripts` to `pyproject.toml`.
- Airflow pinned at 3.2.2 (chart 1.22.0 default), not 3.4.1; the community MLflow chart is at 3.16.0 (latest is 3.19.0). Upgrading requires an ADR.
- The OTel Demo minimal values were only read from the chart, not run for real yet (P0-06 will check). Unknown whether checkout works with an empty `KAFKA_ADDR`.
- gitleaks flags a false-positive `generic-api-key` on the line `valkey:9.2.1-alpine3.24` in `scripts/arm64-images.txt` (the image name contains "key"). Added `# gitleaks:allow` for that line only.
