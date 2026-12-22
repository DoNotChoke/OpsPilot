# TODO — Phase 0 Foundation

> Broken down from `ROADMAP.md` P0-01 → P0-06. The plan, decisions, and risks live in `tasks/plan.md`.
> Each P0 task in ROADMAP is done on a `feat/P0-xx-<slug>` branch, following the workflow in CLAUDE.md §2: write the plan to `docs/progress.md` → code + tests → run for real → evidence → docs → tick `[x]` in ROADMAP.
> **Every cluster-mutating command:** must first check that `kubectl config current-context` == `kind-opspilot`.

**Common DoD for every task** (CLAUDE.md §2):
- `make lint test` is green and new code has tests.
- Workloads have `resources.requests/limits`.
- Images (if any) run on arm64.
- Docs are updated.
- No secrets in git.

---

## T0: Machine setup (2026-12-21) ✅
**Description:** Settle on the container runtime and install the missing tools so T1–T12 can run.
**Acceptance criteria:**
- [x] OrbStack is running; `docker info` reports about 15.7 GiB, arch `aarch64`. `kind-lab` has been deleted.
- [x] `helm`, `gitleaks`, `pre-commit`, `actionlint` and `argocd` are all on PATH.
- [x] Python 3.12.16 installed via uv.
**Verification:** `docker info`, `helm version`, `gitleaks version`, `pre-commit --version`, `uv python list --only-installed | grep 3.12`.
**Depends on:** Answers to Q1, Q2, Q5 in the plan.
**Files:** none (machine install only).
**Size:** XS

---

## T1: git init + uv workspace + `make lint test` green ✅ *(P0-01)*
**Description:** Initialize git (branch `main`, first commit containing the 3 spec files). Create branch `feat/P0-01-scaffold`. Set up a Python 3.12 uv workspace at the root, configure ruff (format + check), mypy strict for `services/` and `evals/`, and pytest (+ hypothesis, pytest-asyncio). Create the directory tree per PROJECT §11; empty directories get a `.gitkeep` or a one-line README. Create a Makefile with all standard targets from CLAUDE.md §3; unimplemented targets print `TODO: <target> (task Pxx-yy)` and exit 0. Create `.gitignore` (`.env`, `.venv`, `data/`, `evals/reports/`) and `.env.example` (`LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL`). Delete the old 3.13 `.venv`, then run `uv sync`.
**Acceptance criteria:**
- [x] `make lint test typecheck` exits 0 on the near-empty repo (with at least 1 sanity test so pytest does not return exit code 5).
- [x] `uv run python --version` prints 3.12.x.
- [x] `make help` lists all targets from CLAUDE.md §3 (plus `test-int`).
**Verification:**
- [x] `make lint test typecheck`
- [x] Manual: `make chaos SCENARIO=S01` prints TODO with the task id.
**Depends on:** T0
**Files:** `pyproject.toml`, `uv.lock`, `Makefile`, `.gitignore`, `.env.example`, `tests/test_sanity.py`, the `.gitkeep` files
**Size:** M

## T2: pre-commit + gitleaks ✅ *(P0-01)*
**Description:** Create `.pre-commit-config.yaml` with these hooks: ruff (format + check), gitleaks, end-of-file-fixer, trailing-whitespace, check-yaml (multi-doc allowed), check-added-large-files. Add `make hooks` to install the hooks. Write a verification script: create a file containing a fake secret in a temp directory (e.g. a self-generated sample AWS key `AKIA…`), stage it, then confirm the commit is blocked.
**Acceptance criteria:**
- [x] `pre-commit run --all-files` green.
- [x] Committing a file containing a fake secret is blocked by gitleaks (with output as evidence).
**Verification:** `scripts/verify-secret-block.sh` (runs in a temporary git worktree, leaves no trace), output pasted into `docs/evidence/P0-01/`.
**Depends on:** T1
**Files:** `.pre-commit-config.yaml`, `.gitleaks.toml` (if an allowlist is needed), `scripts/verify-secret-block.sh`, `Makefile`
**Size:** S

## T3: Docs skeleton + GitHub Actions CI → **closes P0-01** ✅
**Description:** Create the following docs files:
- `docs/progress.md` (in the CLAUDE.md §8 format, with a P0-01 entry).
- `docs/adr/0001-record-architecture-decisions.md`.
- `docs/limitations.md`.
- `versions.md` (table skeleton, not yet filled in).
- `docs/evidence/P0-01/README.md`.

Create `.github/workflows/ci.yml`: runs on PRs and pushes to main; sets up uv, then runs `make lint typecheck test`, plus a gitleaks job. Close the task: ROADMAP P0-01 → `[x]`, commit `chore(repo): scaffold ...`.
**Acceptance criteria:**
- [x] `actionlint` is clean on the workflow.
- [x] All the docs files above exist; `docs/evidence/P0-01/README.md` contains the `make lint test` output and the blocked-secret output.
- [x] ROADMAP P0-01 `[x]`, with results recorded in progress.
**Verification:** `actionlint`; `make lint test`; if a remote exists (Q3), check that CI is green on the PR.
**Depends on:** T1, T2
**File:** `docs/progress.md`, `docs/adr/0001-*.md`, `docs/limitations.md`, `versions.md`, `.github/workflows/ci.yml`, `docs/evidence/P0-01/README.md`
**Size:** M

## T4: Pin versions → **closes P0-02**
**Description:** Look up the latest stable release (as of the working date) of the 24 components listed in ROADMAP P0-02, with **chart version + app version**. For kagent, also record the CRD apiVersion. For each main image, check arm64 with `docker buildx imagetools inspect <image>:<tag>` and record yes / no / unknown. Any row without arm64 must have a workaround, recorded in `docs/limitations.md`. Also record: whether Prometheus or the operator supports the OTLP receiver (decision 4 in the plan); which Tempo chart is still maintained; the values that enable "minimal" for OTel Demo.
**Acceptance criteria:**
- [x] `versions.md` has all 24 rows: name, chart version, app version, source (release URL), arm64, notes.
- [x] Every row with arm64 = no or unknown has a workaround.
**Verification:** script `scripts/check-arm64.sh` reads the image list and prints a table of manifest platforms; output goes into `docs/evidence/P0-02/`.
**Depends on:** T1 (can run in parallel with T5–T6)
**File:** `versions.md`, `scripts/check-arm64.sh`, `docs/limitations.md`, `docs/evidence/P0-02/README.md`
**Size:** M

### ✅ Checkpoint A — Repo and tooling
- [x] `make lint typecheck test` green; `pre-commit run --all-files` green
- [x] Evidence that the fake secret is blocked
- [x] `versions.md` complete; limitations have workarounds (MinIO → SeaweedFS, ADR 0002)
- [x] **User review** (2026-12-21, P0-01..P0-03 merged into main) (especially the kagent/agentgateway versions and the answers to Q3/Q4)

---

## T5: kind cluster `opspilot` + cluster-up/down + preflight ✅ *(P0-03)*
**Description:** Create `infra/kind/cluster.yaml`: 1 control-plane, node image pinned per `versions.md`, `extraPortMappings` 80/443, a note on the containerd socket for Chaos Mesh (to be verified in P1-08). Write the scripts:
- `scripts/preflight.sh`: checks that docker is running, VM RAM ≥ 14 GiB, and the required tools are present.
- `scripts/require-context.sh`: stops if the context ≠ `kind-opspilot`.

Target `cluster-up`: runs preflight, then `kind create cluster --name opspilot`, idempotent (skips if the cluster already exists). Target `cluster-down`: deletes only the `opspilot` cluster and never touches other clusters. Write `docs/local-setup.md` (installing the runtime, allocating RAM, handling other clusters such as `kind-lab`).
**Acceptance criteria:**
- [x] `make cluster-up && kubectl get nodes` shows `Ready`; running `make cluster-up` a second time does not error.
- [x] Preflight fails clearly when docker is stopped or RAM < 14 GiB (tested by faking values via env vars).
- [x] `make cluster-down` does not delete the `kind-lab` cluster. (`--name opspilot` is fixed; `kind-lab` was deleted in T0)
**Verification:** run for real; bats or pytest tests for the preflight RAM parsing (if written in Python).
**Depends on:** T0, T3
**File:** `infra/kind/cluster.yaml`, `scripts/preflight.sh`, `scripts/require-context.sh`, `Makefile`, `docs/local-setup.md`
**Size:** M
**Deviation:** preflight written in Python (`scripts/preflight.py`, with unit tests); `require-context` moved to T7 (P0-04).

## T6: `make status` + `infra/profiles.yaml` → **closes P0-03** (actually uses `infra/profiles.toml`) ✅
**Description:**
- `infra/profiles.yaml`: declares 4 profiles with budgets (core 6, agent 11, data 12, ml 10 GiB) and inheritance (`agent` includes `core`, `data` includes a trimmed-down core).
- `scripts/status.py` (Python 3.12, mypy strict, run via `uv run`):
  - Fetch pods via `kubectl get pods -A -o json`.
  - Parse quantities (`Mi`, `Gi`, `M`, `G`, `k`, bare numbers).
  - Sum `requests.memory` per namespace (including init containers per the k8s rule: max(init) vs sum(containers)).
  - Determine the active profile from the Applications' labels (if ArgoCD is not installed yet, use `--profile`).
  - Print a table, then compare the total against the budget.
  - Exit code: over budget → 2; pods missing requests → warning.
**Acceptance criteria:**
- [x] `make status` runs on an empty cluster and prints totals per namespace along with the budget.
- [x] Unit tests for the quantity parser (including hypothesis property tests: round-trip and summation) and for the init container calculation.
- [x] Over budget (fake JSON fixture) → exit code 2 with a clear message.
**Verification:** `make test`; `make status` on kind; output goes into `docs/evidence/P0-03/`. Closes P0-03.
**Depends on:** T5
**File:** `infra/profiles.yaml`, `scripts/status.py`, `tests/scripts/test_status.py`, `tests/scripts/fixtures/pods.json`, `Makefile`
**Size:** M

## T7: ArgoCD core + in-cluster git server + ADR 0003  *(P0-04 — risk spike)* ✅
**Description:** Write ADR `docs/adr/0003-local-gitops-source.md` before starting, choosing between an in-cluster git server and a GitHub remote. Install ArgoCD core (manifest `core-install.yaml` pinned per `versions.md`, with requests/limits patched in). Deploy a lightweight git server in namespace `gitops`. Target `make gitops-push`: push the current HEAD (including feature branches) to the git server via port-forward. Register the repo in ArgoCD with a `repository` Secret, without real credentials.
**Acceptance criteria:**
- [x] ArgoCD core pods are all Running, with requests/limits.
- [x] A test Application (`infra/k8s/nginx-smoke`) syncs from GitHub, with status `Synced/Healthy`.
- [x] ADR 0003 records the decision, the alternatives, and how it carries over to EKS.
**Verification:** `kubectl get applications -n argocd`; if the spike runs past 2 hours without stabilizing → stop, record it in progress, and ask the user (Q3).
**Depends on:** T6
**File:** `docs/adr/0003-local-gitops-source.md`, `infra/argocd/install/kustomization.yaml`, `infra/k8s/gitops-server/*.yaml`, `scripts/gitops-push.sh`, `Makefile`
**Size:** M
**Deviation:** the GitHub remote now exists, so ADR 0003 points ArgoCD at it over HTTPS; no git server, no `make gitops-push`, no repository Secret. Added AppProject `opspilot` (core install has no `default` project). The context check lives in `scripts/gitops.py`.

## T8: `make up/down PROFILE=` + test nginx app → **closes P0-04** ✅
**Description:**
- Create `infra/argocd/root-<profile>.yaml` (4 files) and `infra/argocd/profiles/<profile>/kustomization.yaml`.
- Each component is an `Application`, labeled `opspilot.io/profile-<p>: "true"` and with a cascade finalizer.
- `make up PROFILE=x`: calls require-context, gitops-push, then applies `root-core` (if the profile needs core) and `root-x`; then waits for Healthy (with a timeout).
- `make down PROFILE=x`: deletes `root-x` and waits for the child resources to be cleaned up.
- Add an `nginx-smoke` app (with requests/limits) to the `core` profile for testing; remove this app in T9.
- Update `scripts/status.py` to read the active profile from labels.
**Acceptance criteria:**
- [x] `make up PROFILE=core` → nginx pod Running; `make status` reports profile `core`.
- [x] `make down PROFILE=core` → the nginx namespace and pods are fully cleaned up.
- [x] `make up PROFILE=foo` fails with a clear error (the profile does not exist in `profiles.toml`).
**Verification:** run for real, output goes into `docs/evidence/P0-04/`; update `docs/gitops.md`. Closes P0-04.
**Depends on:** T7
**File:** `infra/argocd/root-*.yaml`, `infra/argocd/profiles/*/kustomization.yaml`, `infra/argocd/apps/nginx-smoke.yaml`, `Makefile`, `scripts/status.py`, `docs/gitops.md`
**Size:** M
**Deviation:** root Applications are generated by `scripts/gitops.py` (no `root-*.yaml` files); children come from the Helm chart `infra/argocd/apps` (`values.yaml` lists components per profile) instead of per-profile kustomizations; the label is `opspilot.io/profile: <p>`; includes live in `infra/profiles.toml`. `make up` refuses unpushed branches. Smoke app at `infra/k8s/nginx-smoke`.

### ✅ Checkpoint B — Cluster and GitOps
- [x] `make cluster-down && make cluster-up && make up PROFILE=core` rebuilds from scratch with no manual steps
- [x] `make status` is correct; `make lint test` green
- [ ] **User review** of the profile mechanism and ADR 0003

---

## T9: End-to-end metrics: trimmed-down kube-prometheus-stack + Grafana  *(P0-05)* ✅
**Description:** Create the `kube-prometheus-stack` Application (core profile, namespace `observability`) with trimmed-down values:
- Disable scraping of kubeControllerManager, kubeScheduler, kubeEtcd, kubeProxy (not suited to kind).
- Retention 2d; 1 replica Alertmanager.
- Enable the OTLP receiver and the remote-write receiver for Prometheus (per the T4 findings).
- Grafana bundled with the chart, with the Prometheus datasource pre-provisioned.
- Every container has requests/limits.

Remove `nginx-smoke`. Add `make port-forward` for Grafana (admin password read from a Secret, not hard-coded).
**Acceptance criteria:**
- [x] The Grafana dashboard "Kubernetes / Compute Resources / Cluster" has data.
- [x] `make status` shows namespace `observability` under ~1.5 GiB of requests. (metrics part; 2.0 GiB in total with Loki, Tempo and the Collector)
- [x] A test call to Prometheus's `/api/v1/otlp/v1/metrics` endpoint (or remote-write) receives data.
**Verification:** Grafana screenshot, `make status` output.
**Depends on:** T8
**File:** `infra/argocd/apps/kube-prometheus-stack.yaml`, `observability/values/kube-prometheus-stack.yaml`, `infra/argocd/profiles/core/kustomization.yaml`, `Makefile`
**Size:** M

## T10: Traces and logs: Loki + Tempo (service graph) + OTel Collector → **closes P0-05** ✅
**Description:**
- Loki single-binary, filesystem storage.
- Tempo monolithic, with metrics-generator enabled (`service-graphs` + `span-metrics`) and remote-writing to Prometheus.
- OTel Collector (mode deployment, chart `opentelemetry-collector`): receiver OTLP gRPC/HTTP; exporter metrics → Prometheus (OTLP), logs → Loki (OTLP), traces → Tempo (OTLP).
- Collector config is stored in `observability/otel-collector/`.
- Provision the Loki and Tempo datasources in Grafana (serviceMap → Prometheus, traces→logs → Loki).

Verify with `telemetrygen` running as a one-off Job that sends traces, logs, and metrics with `service.name=smoke`.
**Acceptance criteria:**
- [x] `smoke` data shows up in all of Prometheus, Loki, and Tempo. The Tempo service graph has at least 1 edge: telemetrygen must emit parent/child spans between 2 services; if that does not work, use the shop's traces in T12.
- [x] `make up PROFILE=core` (without the shop yet) gives total requests **≤ 4 GiB** per `make status`.
- [x] `docs/observability.md` describes the data flow, ports, and limitations.
**Verification:** Grafana Explore queries for all 3 sources; `make status` output; evidence in `docs/evidence/P0-05/`. Closes P0-05.
**Depends on:** T9
**File:** `infra/argocd/apps/{loki,tempo,otel-collector}.yaml`, `observability/values/{loki,tempo,otel-collector}.yaml`, `observability/smoke/telemetrygen-job.yaml`, `docs/observability.md`
**Deviation:** `telemetrygen` replaced by an integration test (`make test-int`) that sends a two-service trace and asserts on every backend. Components are declared in `infra/argocd/apps/values.yaml`; Collector config lives in `observability/values/otel-collector.yaml`.
**Size:** M (close to L; if it grows, split Loki and Tempo into 2 tasks)

## T11: OTel Demo minimal + flagd + `target/README.md`  *(P0-06)* ✅
**Description:** Create the `otel-demo` Application in namespace `shop`, with values in `target/values/otel-demo.yaml`:
- Disable Kafka and its consumers (accounting, fraud-detection); disable the collector, Jaeger, Prometheus, Grafana, and OpenSearch bundled with the demo.
- Set `OTEL_EXPORTER_OTLP_ENDPOINT` to point to the collector in `observability`.
- Load-generator at a light level (e.g. 2–5 users).
- flagd enabled; every component has requests/limits.

Once it is running:
- Get the actual service list with `kubectl get deploy -n shop`.
- Get the actual flag list from the flagd ConfigMap.
- Record both in `target/README.md`, with a mapping table against PROJECT §8.1 (which services/flags S01–S10 use, and how they differ).
**Acceptance criteria:**
- [x] All pods in `shop` are Running; the frontend returns 200 via port-forward.
- [x] `target/README.md` has the service list, the flag list (real names + descriptions), and the S01–S10 mapping table.
- [x] The demo images run natively on arm64 (no pod uses emulation, or if any does, it is recorded in limitations).
**Deviation:** flagd mounts `flagd-config` directly (no flagd-ui), ArgoCD `selfHeal` is off for the shop, and the load generator's browser traffic and `ask_agent` task are removed. Dashboards live in `observability/dashboards/`.
**Verification:** `kubectl get pods -n shop`; `curl` the frontend; `kubectl get cm -n shop <flagd-config> -o yaml`.
**Depends on:** T10
**File:** `infra/argocd/apps/otel-demo.yaml`, `target/values/otel-demo.yaml`, `target/README.md`, `infra/argocd/profiles/core/kustomization.yaml`
**Size:** M

## T12: Core profile acceptance → **closes P0-06** and Phase 0 ✅
**Description:** Verify that the shop's telemetry flows through all 3 pipelines. Create a Grafana "Shop RED" dashboard from Tempo span-metrics (provisioned via a ConfigMap in `observability/dashboards/`). Measure with `make status`; if > 6 GiB, lower requests or disable more services (recorded in `target/README.md`). Capture evidence. Update ROADMAP, progress, and the root README (Phase 0 quickstart).
**Acceptance criteria:**
- [x] The Tempo service graph shows the shop topology (frontend → checkout → payment, …).
- [x] The RED dashboard has rate, errors, and p99 for each service.
- [x] `make status` with profile `core` ≤ 6 GiB.
- [x] Clean rebuild: `make cluster-down && make cluster-up && make up PROFILE=core` → meets all 3 criteria above (measure the rebuild time).
**Verification:** screenshots of the service graph and RED dashboard, `make status` output, rebuild time → `docs/evidence/P0-06/`. Closes P0-06.
**Depends on:** T11
**File:** `observability/dashboards/shop-red.json`, `infra/argocd/apps/dashboards.yaml`, `docs/evidence/P0-06/README.md`, `README.md`, `ROADMAP.md`, `docs/progress.md`
**Size:** S–M

### ✅ Checkpoint C — Phase 0 complete
- [x] ROADMAP P0-01 → P0-06 all `[x]`, each task has `docs/evidence/P0-0x/`
- [x] `make lint typecheck test` green; pre-commit green; no secrets
- [x] Profile `core` ≤ 6 GiB; clean rebuild from scratch
- [x] `target/README.md` ready for P1-08 (real service/flag names)
- [ ] **User review before moving to Phase 1** (P1-01 LLM requires renting a GPU → costs money, must be approved)
