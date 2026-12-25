# Local development

## Requirements
- macOS arm64, OrbStack (VM ≥ 14 GiB, see `docs/local-setup.md` from P0-03)
- `uv` (Python 3.12 is installed by uv according to `.python-version`)
- `gitleaks`, `actionlint`, `shellcheck`, `promtool` (`brew install gitleaks actionlint shellcheck prometheus`)
- `kind`, `kubectl`, `helm` (used from P0-03)

## Getting started
```bash
uv sync            # create .venv (Python 3.12) + dev deps
make hooks         # install pre-commit into .git/hooks
cp .env.example .env
make lint typecheck test
```

## Makefile targets
`make help` lists all targets. A target not implemented yet prints `TODO: ... (task Pxx-yy)` and exits 0. `tests/test_repo_contract.py` checks this contract, so when you finish a target remember to remove it from `TODO_TARGETS`.

| Target | What it does |
|---|---|
| `lint` | `ruff format --check` + `ruff check` (including the required-docstring rule for public functions) + `shellcheck` |
| `typecheck` | `mypy --strict` on the whole repo |
| `test` | pytest, skipping tests marked `@pytest.mark.integration` |
| `test-int` | integration tests against real backends on kind (from P1-04) |
| `build SVC=opsdata-mcp` | builds a service for arm64 and amd64, loads the native image into kind and restarts it. `make up` builds the images that the profile runs and the cluster lacks |
| `llm-smoke [CALLS=10]` | checks the model endpoint in `.env`, see `docs/llm.md` |
| `fmt` | auto-format + autofix |
| `hooks` | install pre-commit |
| `check-arm64` | checks each image in `scripts/arm64-images.txt` for `linux/arm64` using `docker buildx imagetools inspect --raw` (registry read-only). When changing a version in `versions.md`, update this list and rerun |

## Services in `services/`
Each service is a folder with the same layout; copy `opsdata_mcp` for a new one:

| File | Purpose |
|---|---|
| `pyproject.toml` | Name, version (= image tag) and dependencies; also add the folder to the workspace in the root file |
| `__main__.py` | Settings from `<PREFIX>_*` variables, and start |
| `tools.py` | MCP tools and their descriptions |
| `backends/` | Access to other systems, behind a `Protocol` |
| `chart/` | Helm chart; `appVersion` = the version in `pyproject.toml` |

`services/common` adds `/mcp`, `/healthz`, `/metrics`, JSON logs and traces. `services/Dockerfile` builds all of them. `tests/test_build.py` checks the layout of every folder that has a chart. Tool output must match a schema in `contracts/`.

## Python scripts in `scripts/`
`scripts/` is a package (has `__init__.py`) and the repo root is on pytest's `pythonpath`, so tests import as `from scripts.<module> import ...` (e.g. `from scripts.check_arm64 import ...`). Pure functions (parsing, classification) must have unit tests that make no network calls; external CLI calls are injected as a `runner`.

## Code conventions
- Every function has a 1–2 line docstring; few comments, only to explain "why".
- Configure via `pydantic-settings` with a per-service env prefix. Do not hard-code URLs or keys.
- Commit with Conventional Commits (`feat(opsdata-mcp): ...`); branch `feat/<task-id>-<slug>`.

## Secret
- `.env` and `.env.*` (except `.env.example`) are already in `.gitignore`.
- The `gitleaks-system` hook scans staged files on every commit. CI rescans the full git history.
- `scripts/verify-secret-block.sh` proves a commit with a fake secret is blocked (runs in a temporary git worktree, leaves no trace).
- The upstream gitleaks hook lacks `pass_filenames: false`, so the repo sets an override in `.pre-commit-config.yaml`.

## CI
`.github/workflows/ci.yml`: on PRs and pushes to `main`, runs `uv sync --locked` → `make lint` → `make typecheck` → `make test` → `gitleaks git`. gitleaks is installed from the official release (pinned version), so the secret-scan test also runs in CI.

## Limitations
- There is no GitHub remote yet, so CI has only been checked with `actionlint` (`docs/limitations.md` L1).
- macOS ships GNU make 3.81, so the Makefile only uses compatible syntax.
