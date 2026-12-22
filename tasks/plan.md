# Implementation plan: Phase 0 — Foundation

Source specs: `PROJECT.md` (design), `ROADMAP.md` §Phase 0 (P0-01 → P0-06), `CLAUDE.md` (working rules).
Drafted: 2026-12-21. Per the Gantt chart, Phase 0 starts 2026-12-28 and lasts about 4 days.

> `ROADMAP.md` remains the source of truth for task status (`[ ]` → `[x]`). This file only breaks the 6 P0 tasks into small slices (S/M) to implement and verify step by step. The checklist lives in `tasks/todo.md`.

## Overview

Phase 0 lays the foundation for every later phase, consisting of:
1. A repo with standard tooling (uv, ruff, mypy, pytest, pre-commit/gitleaks, CI).
2. Pinned component versions.
3. Kind cluster `opspilot` with `make status` measuring RAM against the profile budget.
4. GitOps via ArgoCD core, toggled with `make up/down PROFILE=...`.
5. Observability core: Prometheus, Alertmanager, Loki, Tempo, Grafana, OTel Collector.
6. OTel Demo (minimal) + flagd as the target system, with telemetry flowing into the stack from step 5.

**End-of-phase result:** `make cluster-up && make up PROFILE=core` rebuilds everything. Grafana shows the shop's RED metrics and Tempo service graph. Total requests ≤ 6 GiB.

## Environment status (checked 2026-12-21)

| Item | Status | Impact |
|---|---|---|
| Repo | Only 3 `.md` files + `.venv` (Python 3.13). **Not a git repo yet** | T1 must `git init` and recreate the venv with Python 3.12 |
| Python | Only 3.13 and 3.9 (system) | `uv python install 3.12` |
| uv / kind / kubectl / docker CLI | uv 0.13.13, kind 0.33.0, kubectl 1.36.1, Docker CLI 29.10 | Good enough; official versions pinned in P0-02 |
| Container runtime | **No OrbStack.** Docker Desktop is installed but **not running** | Runtime must be decided (Open question Q1) |
| Missing | `helm`, `pre-commit`, `gitleaks`, `argocd` CLI, `gh` | Install in T0 (needs the user's approval) |
| kube context | Pointing at `kind-lab` (another kind cluster) | Every cluster-mutating command must check for `kind-opspilot` itself (CLAUDE.md §4). The `lab` cluster running in parallel will eat RAM (Q2) |
| GNU make | 3.81 (the macOS version) | Makefile uses only 3.81-compatible syntax (no `.ONESHELL`, no `file` function) |

## Architecture decisions (proposed; finalized as ADRs during implementation)

1. **Repo source for ArgoCD locally:** *(superseded: ADR 0003 points ArgoCD at the public GitHub repo; no in-cluster git server.)* Original proposal was to run a **lightweight in-cluster git server** (namespace `gitops`, e.g. soft-serve or git-http-backend). `make up` will `git push` the current HEAD there before syncing. Rationale:
   - Keeps the same GitOps mechanism as on EKS.
   - No GitHub remote or credentials needed.
   - ArgoCD core has no API server, so `argocd app create --local` is awkward.
   - Fallback: point directly at the GitHub repo (if one exists, see Q3).
   - → ADR `0003-local-gitops-source.md` (T7; number 0002 is already taken by SeaweedFS).
2. **Profile mechanism:** each profile has a root Application `root-<profile>` pointing to the Helm chart `infra/argocd/apps` (parameter `profile`), which renders the child `Application`s from `values.yaml` (as built; ADR 0003).
   - Root and child Applications carry the label `opspilot.io/profile: <p>` so `make status` knows which profile is active, and the finalizer `resources-finalizer.argocd.argoproj.io` so `make down` cascades the deletion.
   - `make up PROFILE=agent` = apply `root-core` + `root-agent`. `make down PROFILE=agent` deletes only `root-agent`.
   - This still follows the app-of-apps + label approach described in ROADMAP P0-04. → recorded together in ADR 0003.
3. **RAM budget defined in one place:** `infra/profiles.yaml` declares the budgets and profile inheritance (`agent` ⊃ `core`). `make status` (a tested Python script) reads this file.
   - **Count every namespace, including `kube-system`.** Stricter, but honest.
   - Exit with code ≠ 0 when over budget, so eval/CI can use it.
4. **Metrics from the OTel Collector into Prometheus:** prefer **Prometheus's native OTLP receiver** (`enableOTLPReceiver`) and also enable the remote-write receiver for the Tempo metrics-generator (service graph). If the pinned version does not support it, fall back to the `prometheusremotewrite` exporter. Finalized in T9.
5. **Use the Grafana bundled with kube-prometheus-stack** instead of installing a separate Grafana, to save RAM. The Prometheus, Loki, and Tempo datasources are provisioned via values, with service map and trace→logs configured.
6. **Loki single-binary uses filesystem storage** (local-path PVC), because the `core` profile has no object storage yet (SeaweedFS, ADR 0002). **Tempo monolithic** also uses the filesystem.
7. **OTel Demo "minimal mode":** the Helm chart has no minimal flag, so each component must be disabled individually in values. Disable Kafka and its consumers (accounting, fraud-detection), and disable the collector, Jaeger, Prometheus, Grafana, and OpenSearch bundled with the demo. The OTLP endpoint points to the `observability` collector.

### Expected RAM budget for the core profile (requests, to be re-measured)

| Group | Estimate |
|---|---|
| kube-system (kind: coredns, kindnet, local-path…) | ~0.35 GiB |
| ArgoCD core | ~0.5 GiB (measured 528 Mi) |
| Prometheus (retention 2d) + operator + KSM + node-exporter + Alertmanager | ~1.1 GiB |
| Grafana | ~0.2 GiB |
| Loki + Tempo + OTel Collector | ~0.9 GiB |
| **Total before shop** (P0-05 target ≤ 4 GiB) | **~3.2 GiB** |
| OTel Demo minimal + flagd + load-generator | ~1.5–2.2 GiB |
| **Core total** (≤ 6 GiB) | **~4.7–5.4 GiB** |

## Dependency graph

```
T0 Machine setup (human approves tool installs, settles the runtime)
 └─ P0-01 Scaffold
     ├─ T1 git + uv workspace + lint/test + Makefile skeleton
     │   ├─ T2 pre-commit + gitleaks
     │   └─ T3 docs skeleton + CI GitHub Actions
     ├─ P0-02 ── T4 versions.md (needs web)        ┐ can run in parallel
     └─ P0-03 ── T5 kind cluster-up/down + preflight┘
                  └─ T6 make status + profiles.yaml
                      └─ P0-04 ── T7 ArgoCD core + GitHub source (risk spike)
                                   └─ T8 make up/down PROFILE + test nginx app
                                       └─ P0-05 ── T9  metrics: kube-prometheus-stack + Grafana
                                                    └─ T10 traces/logs: Loki + Tempo + OTel Collector
                                                        └─ P0-06 ── T11 OTel Demo minimal + flagd + target/README
                                                                     └─ T12 core acceptance: service graph, RED, ≤ 6 GiB
```

**Can run in parallel:**
- T4 (P0-02) runs in parallel with T5–T6.
- P1-01 (LLM on a rented GPU) depends only on P0-01, so it can be prepared in parallel. However, renting a GPU costs money, so the user must decide.

**Must be sequential:** T5 → T12, since they all touch the same cluster and the same ArgoCD chain.

## Task list

Details (acceptance criteria, verification steps, expected files) are in `tasks/todo.md`.

### Step 0: Setup
- [x] T0: Machine setup (runtime, tools, Python 3.12) — *needs the user*

### Phase A: Repo and tooling (P0-01, P0-02)
- [x] T1: git init + uv workspace + `make lint test` green
- [x] T2: pre-commit + gitleaks block a fake secret
- [x] T3: Docs skeleton + GitHub Actions CI → **closes P0-01**
- [x] T4: `versions.md` with the full table + arm64 column → **closes P0-02**

### Checkpoint A
- [ ] `make lint test` green; pre-commit blocks secrets; `versions.md` complete; user review

### Phase B: Cluster and GitOps (P0-03, P0-04)
- [x] T5: kind cluster `opspilot` + `make cluster-up/down` + preflight RAM
- [x] T6: `make status` + `infra/profiles.yaml` → **closes P0-03**
- [x] T7: ArgoCD core + GitHub source + ADR 0003
- [x] T8: `make up/down PROFILE=` + test nginx app → **closes P0-04**

### Checkpoint B
- [x] `make cluster-down && make cluster-up && make up PROFILE=core` rebuilds from scratch (1m41s); nginx can be toggled on/off
- [ ] user review

### Phase C: Observability and the target system (P0-05, P0-06)
- [x] T9: trimmed-down kube-prometheus-stack + Grafana shows cluster metrics
- [x] T10: Loki + Tempo (service graph) + OTel Collector, verified with `make test-int` → **closes P0-05**
- [x] T11: OTel Demo minimal + flagd pointed at the collector + `target/README.md`
- [x] T12: Core acceptance (service graph, RED dashboard, ≤ 6 GiB, evidence) → **closes P0-06**

### Checkpoint C — Phase 0 complete
- [ ] Every P0-01 → P0-06 acceptance check has evidence in `docs/evidence/`
- [ ] All 6 P0 tasks in ROADMAP are `[x]`; `docs/progress.md` updated
- [ ] Clean rebuild from `make cluster-up` in ≤ 20 minutes
- [ ] User review before moving to Phase 1

## Risks and mitigations

| Risk | Level | Mitigation |
|---|---|---|
| No OrbStack yet, Docker Desktop is off | High (blocks T5) | Decide in T0 (Q1). If using Docker Desktop, allocate ≥ 16 GB to the VM and record it in `docs/local-setup.md` |
| `kind-lab` cluster running in parallel eats RAM, wrong context | High | Preflight in the Makefile: every cluster-mutating target calls `scripts/require-context.sh` (must be `kind-opspilot`); pause `kind-lab` while working (Q2) |
| ArgoCD core + local repo source more complex than expected | Medium | Do T7 as a spike first (≤ 2 hours); if it does not work out, switch to a GitHub remote (Q3) and record it in an ADR |
| OTel Demo exceeds the 6 GiB budget | Medium | Disable more services not used in scenarios S01–S10; lower requests; record the mapping |
| OTel Demo service/flag names differ from PROJECT §8.1 | Medium | T11 pulls the real list from the installed chart and updates `target/README.md`; record the differences (e.g. `product-catalog`) for P1-08 |
| amd64-only images | Low–Medium | T4 checks each image with `docker buildx imagetools inspect`; record in `docs/limitations.md` |
| No GitHub remote, so CI cannot run for real yet | Low | Verify syntax with `actionlint`; run for real once a remote exists |
| The pre-commit gitleaks hook needs a Go toolchain | Low | Use the `gitleaks-system` hook + `brew install gitleaks`, or let pre-commit bootstrap Go itself |
| GNU make 3.81 lacks features | Low | Keep the Makefile simple, push logic into `scripts/` |

## User decisions (2026-12-21)

- **Q1 — Runtime:** use OrbStack. Installed, VM allocated `memory_mib=16384` (docker reports about 15.7 GiB, arch aarch64). Docker Desktop is still on the machine but turned off.
- **Q2 — `kind-lab`:** deleted (`kind delete cluster --name lab`).
- **Q3 — GitHub:** the user will create the repo later. For now there is only local git; CI is checked only with `actionlint`. ArgoCD uses the in-cluster git server.
  - **Update:** the repo `github.com/DoNotChoke/OpsPilot` now exists, CI runs on it, and ArgoCD reads it directly (ADR 0003).
- **Q4 — Merge:** the user reviews each `feat/*` branch first; the agent **does not merge** into `main` on its own.
  - **Update (2026-12-22):** the agent merges finished `feat/*` branches into `main` directly once checks and acceptance pass.
- **Q5 — Tools:** installed helm 4.3.3, gitleaks 8.30.1, actionlint 1.7.12, argocd 3.6.7, pre-commit 4.3.0, and Python 3.12.16 (via uv).

**Additional conventions:**
- Every function always has a 1–2 line docstring; few comments.
- Commits carry only the user's name, with no `Co-Authored-By`.
