# ROADMAP — OpsPilot (12 weeks, runnable MVP by week 4)

> Usage: the coding agent picks the first `[ ]` task whose dependencies are all met, follows the loop in `CLAUDE.md §2`, and marks it `[x]` when done.
> Each task has: **Goal · Depends on · Profile · Work · Output · Acceptance · Evidence**.
> Dates are for reference only. Order and dependencies are what actually bind.

## Strategy
1. **MVP first, expand later.** Weeks 1–4 complete the agent layer + chaos eval, with data pulled straight from Prometheus/Loki/Tempo. From then on there is always a runnable demo.
2. Weeks 5–9 build the data platform and ML. `opsdata-mcp` has pluggable backends, so v2 only swaps the data source without touching the agents.
3. Weeks 10–11 integrate, measure ablations, and harden operations. Week 12 goes to EKS for one day, then wraps up the docs.

## Overview

```mermaid
gantt
  dateFormat  YYYY-MM-DD
  axisFormat  T%W
  section Foundation
  P0 Foundation            :p0, 2026-12-28, 4d
  section MVP agent
  P1 Agent + chaos eval    :p1, after p0, 24d
  M1 Demo MVP              :milestone, m1, after p1, 0d
  section Data + ML
  P2 Data platform         :p2, after m1, 21d
  P3 ML platform           :p3, after p2, 14d
  M2 Pipeline data→model   :milestone, m2, after p3, 0d
  section Wrap-up
  P4 Integration + ablation   :p4, after m2, 7d
  P5 Ops hardening         :p5, after p4, 7d
  P6 EKS day + docs        :p6, after p5, 7d
  M3 Handover              :milestone, m3, after p6, 0d
```

| Week | Phase / task | Milestone |
|---|---|---|
| 1 | P0-01 → P0-06, P1-01 | Cluster + shop + observability running locally |
| 2 | P1-02 → P1-05 | First agent calls a real tool |
| 3 | P1-06 → P1-09 | 5 agent + HITL + chaos + alert-bridge |
| 4 | P1-10, P1-11 | **M1: MVP demo + baseline eval report** |
| 5 | P2-01 → P2-03 | Telemetry into Kafka, generator running |
| 6 | P2-04 → P2-06 | Lakehouse bronze → gold |
| 7 | P2-07 → P2-09 | Flink + Airflow + governance |
| 8 | P3-01 → P3-03 | Feast + 2 model |
| 9 | P3-04 → P3-06 | **M2: KFP → MLflow → KServe → drift** |
| 10 | P4-01 → P4-05 | Hybrid RCA, ablation, flywheel |
| 11 | P5-01 → P5-06 | CI/CD + eval gate + security + IaC |
| 12 | P6-01 → P6-04 | **M3: EKS day, docs, CV** |

---

## Phase 0 — Foundation (week 1)

### [x] P0-01 Scaffold repo
- **Goal:** repo structured as in PROJECT §11, tooling works.
- **Depends on:** —
- **Work:** uv workspace; `ruff`, `mypy`, `pytest`, pre-commit (ruff, gitleaks, end-of-file); `.gitignore`, `.env.example`; Makefile with empty targets that print "TODO"; `docs/progress.md`, `docs/adr/0001-record-architecture-decisions.md`, `docs/limitations.md`; GitHub Actions runs `make lint test` on PRs.
- **Output:** repo skeleton, `versions.md` (not filled in yet).
- **Acceptance:** `make lint test` green on the empty repo; pre-commit blocks a fake secret.
- **Evidence:** `docs/evidence/P0-01/`.

### [x] P0-02 Pin versions
- **Goal:** pin the latest stable version of the main components.
- **Depends on:** P0-01
- **Work:** look up the latest releases and record them in `versions.md`: kind, Kubernetes, ArgoCD, kube-prometheus-stack, Loki, Tempo, Grafana, OTel Collector, OTel Demo chart, kagent (chart + CRD API version), agentgateway, Chaos Mesh, Strimzi, Flink operator, Spark operator, Airflow chart, Trino, Lakekeeper, MinIO, Feast, KFP, MLflow, KServe, vLLM. For each component also note whether an arm64 image exists (yes/no/unknown).
- **Acceptance:** `versions.md` table complete; every "no arm64" row has a workaround.

### [x] P0-03 kind cluster + basic Makefile
- **Goal:** `make cluster-up/down/status` works on OrbStack.
- **Depends on:** P0-01
- **Work:** `infra/kind/cluster.yaml` (1 control-plane, port mapping 80/443, `extraMounts` if Chaos Mesh needs it); script that checks VM RAM ≥ 14 GiB; `make status` prints total `requests.memory` per namespace against the profile budget; write OrbStack install instructions in `docs/local-setup.md`.
- **Acceptance:** `make cluster-up && kubectl get nodes` shows Ready; `make status` runs.

### [x] P0-04 GitOps bootstrap (ArgoCD core + profile)
- **Goal:** turn component groups on/off with `make up/down PROFILE=...`.
- **Depends on:** P0-03
- **Work:** install ArgoCD core; `infra/argocd/root.yaml` in app-of-apps style; each component is an `Application` labeled `profile=core|agent|data|ml`; `make up PROFILE=x` enables the apps with that label (plus core if the profile needs it), `make down` deletes the apps. The repo is loaded from a local path (ArgoCD points at an in-cluster git server, or `argocd app create --local`); document the approach in an ADR.
- **Acceptance:** enable a test nginx app via the `core` profile, then disable it.
- **As built:** ArgoCD reads the GitHub repo at the pushed branch; one `root-<profile>` app per profile renders child apps from the Helm chart `infra/argocd/apps` (ADR 0003, `docs/gitops.md`).

### [x] P0-05 Observability core
- **Goal:** Prometheus, Alertmanager, Loki, Tempo, Grafana, OTel Collector running within budget.
- **Depends on:** P0-04
- **Work:** slimmed-down kube-prometheus-stack (unneeded exporters disabled, 2-day retention); Loki single-binary; Tempo monolithic with **service graph** enabled (metrics-generator); OTel Collector (deployment) receives OTLP and forwards to Prom (remote write or exporter), Loki, Tempo. Grafana with datasources preconfigured.
- **Acceptance:** `make up PROFILE=core` gives total requests ≤ 4 GiB (excluding the shop); Grafana shows cluster metrics.

### [x] P0-06 Target system: OTel Demo (minimal) + flagd
- **Goal:** shop running with traffic, telemetry flowing into P0-05.
- **Depends on:** P0-05
- **Work:** OTel Demo chart in namespace `shop` with minimal mode enabled (no internal Kafka); disable the demo's bundled collector/Grafana and point it at our own collector; enable the load-generator at a light level; list the **real service names** and **real flagd flag names** in `target/README.md`.
- **Acceptance:** Tempo service graph shows the shop topology; `core` profile ≤ 6 GiB; `target/README.md` lists the services and flags.
- **Evidence:** screenshot of the service graph, Grafana RED dashboard.

---

## Phase 1 — MVP agent + chaos eval (weeks 1–4)

### [x] P1-01 LLM endpoint (rented GPU machine)
- **Goal:** vLLM Qwen3-8B with tool calling, securely reachable from kind.
- **Depends on:** P0-01
- **Work:** `llm/setup.sh` installs and runs vLLM (OpenAI API, tool-call parser suited to Qwen3, `--api-key`, sensible context limit); `llm/tunnel.md` documents Cloudflare Tunnel or Tailscale; `make llm-smoke` sends 1 chat prompt and 1 tool-call request, then checks that `tool_calls` is valid JSON; `llm/bench.py` measures TTFT and tokens/s at concurrency 1/4/8.
- **Acceptance:** smoke passes with 10/10 valid tool calls; benchmark saved in `docs/evidence/P1-01/`.
- **Note:** the script must rebuild everything in ≤ 15 minutes, since the rented machine may be cut off.

### [x] P1-02 agentgateway
- **Goal:** a single entry point for `/v1` (LLM), `/mcp`, `/a2a`.
- **Depends on:** P0-05, P1-01
- **Profile:** agent
- **Work:** deploy agentgateway; route `/v1` to `LLM_BASE_URL` (key from a Secret); pre-create `/mcp` and `/a2a` routes (no backend yet); API keys for internal clients; rate limiting; enable metrics + tracing; prepare a policy that masks PII/secrets in prompts (regex for IP, token, email).
- **Acceptance:** calling `/v1/chat/completions` through the gateway succeeds; exceeding the rate limit returns 429; metric `requests_total` appears in Prometheus.

### [x] P1-03 kagent + agent smoke
- **Goal:** kagent running, with 1 test agent using built-in read-only tools.
- **Depends on:** P1-02
- **Profile:** agent
- **Work:** install kagent (pinned version); run `kubectl explain` on the CRDs and record the real fields in `agents/README.md`; create a `ModelConfig` pointing at gateway `/v1`; create agent `k8s-smoke` using a read-only subset of kagent-tools (`toolNames`); create read-only RBAC for the agent.
- **Acceptance:** asking in the kagent UI "List failing pods in namespace shop" makes the agent call the right tool and answer correctly; the trace appears in Tempo/Langfuse.
- **Evidence:** kagent UI screenshot showing the tool call.

### [x] P1-04 `opsdata-mcp` v1 (backend Prometheus / Loki / Tempo / k8s)
- **Goal:** 5 tools that read operational data, following the signatures in PROJECT §6.2 (except `rank_root_cause`, `run_readonly_sql`).
- **Depends on:** P1-03
- **Work:** FastAPI + MCP SDK; interfaces `HealthBackend`, `TopologyBackend`, `LogBackend`, `TraceBackend`, `ChangeBackend` with v1 implementations (PromQL RED, Tempo service graph, LogQL, TraceQL, rollout history + differences between snapshots of Deployments and the flagd ConfigMap); short cache (TTL 15s); Helm chart; `RemoteMCPServer` pointing through gateway `/mcp`.
- **Acceptance:** unit + integration tests (`make test-int`) against the real shop; p95 latency per tool < 500 ms locally; output matches the JSON schemas in `contracts/`.

### [x] P1-05 `action-mcp` (allowlist + dry-run + audit)
- **Goal:** safe actions per PROJECT §6.2.
- **Depends on:** P1-03
- **Work:** `propose_remediation` (validate allowlist, server-side dry-run, return diff, store proposal with TTL), `apply_remediation`, `verify_slo`, `get_incident_timeline`, `write_postmortem` (writes to S3 object storage — SeaweedFS, or a temp directory if not available yet); ServiceAccount + Role scoped to `shop` only; JSON audit log.
- **Acceptance:** property-based tests prove that no input can slip through the allowlist to produce a delete/exec command or touch another namespace; integration test: rolling back deployment `currency` succeeds on kind; RBAC: the server's SA is denied `get` in `kube-system`.

### [x] P1-06 `rag-mcp` v0
- **Goal:** search runbooks and postmortems.
- **Depends on:** P1-03
- **Work:** pgvector; `docs/runbooks/` with about 12 runbooks covering the fault_types (self-written, short); chunk + embed script (small embedding model on CPU, or an embedding endpoint on the GPU machine); hybrid search (BM25 + vector) + simple rerank; tools `search_runbook`, `similar_incidents`.
- **Acceptance:** a set of 20 test questions (`evals/rag_questions.yaml`) reaches recall@3 ≥ 0.8; tests pass.

### [x] P1-07 Five agents + HITL + output contract
- **Goal:** all 5 agents from PROJECT §6.1, with HITL.
- **Depends on:** P1-04, P1-05, P1-06
- **Work:** Helm chart `agents/` generates `Agent` CRDs; prompts live in `agents/prompts/*.md` (versioned); `requireApproval: [apply_remediation]`; rca-agent and remediation-agent must return JSON per `contracts/rca_report.schema.json` and `remediation_proposal.schema.json`; commander calls sub-agents via `Agent`-type tools.
- **Acceptance:** run an incident by hand (enable the payment failure flag) → ask commander → receive a schema-valid RCAReport → remediation stops at "Approval required" → Approve → flag is turned off → `verify_slo` reports recovery.
- **Evidence:** sequence of kagent UI screenshots (approval required → approved), trace of the full A2A tree.

### [x] P1-08 Chaos Mesh + injector + truth
- **Goal:** inject the 10 scenarios from PROJECT §8.1, recording truth each time.
- **Depends on:** P0-06
- **Work:** install Chaos Mesh (runtime/socket config for kind); `target/scenarios/S01..S10.yaml` (Chaos Mesh manifests, flagd operations, or faulty-deploy scripts); CLI `target/injector.py inject S01 --duration 10m` writes truth JSONL (local: `./data/truth/`; once SeaweedFS exists, write to S3 bucket `truth`); `make chaos SCENARIO=S01`.
- **Acceptance:** run each scenario and observe its impact in Grafana; record in limitations which scenarios cannot run on kind, along with replacement scenarios.
- **Evidence:** table of the 10 scenarios with impact screenshots.

### [x] P1-09 Alert rules + `alert-bridge` (MVP, no Kafka yet)
- **Goal:** alerts automatically open incidents for commander.
- **Depends on:** P1-07, P1-08
- **Work:** PrometheusRules for RED (error ratio, p99 vs. baseline, restarts, CPU/mem saturation); `alert-bridge` receives Alertmanager webhooks, computes fingerprints, groups alerts within a 2-minute window by topology (same subgraph → one incident), creates an `incident_id`, calls commander over A2A through gateway `/a2a`, and stores state in Postgres or SQLite.
- **Acceptance:** injecting S06 produces exactly 1 incident (not N incidents); property test for the grouping function; kagent UI shows a session created by alert-bridge.

### [x] P1-10 Eval harness
- **Goal:** fully automated end-to-end scoring.
- **Depends on:** P1-09
- **Work:** `evals/runner.py`: for each scenario × run: warm-up → inject → wait for incident → follow the session (A2A) → capture RCAReport and Proposal → **approver** per PROJECT §8.3 → wait for verify → stop chaos → cool-down; `evals/scorer.py` computes every metric in PROJECT §8.2; outputs `evals/reports/<ts>/report.json` + `report.md` (per-scenario table + totals); optionally pushes to a Langfuse dataset/experiment; `make eval`.
- **Acceptance:** `make eval SCENARIOS=S01..S10 RUNS=2` runs to completion with no manual intervention; scorer has tests (including edge cases: no alert, RCAReport with invalid schema, rejected proposal).

### [ ] P1-11 M1 — Baseline report + demo
- **Goal:** lock in the MVP results.
- **Depends on:** P1-10
- **Work:** run the full eval; add baseline (a) "highest anomaly" (computed directly from `get_service_health`, no LLM); write `docs/results-mvp.md` (tables, per-scenario error analysis); record a 3–5 minute demo video; update the README.
- **Acceptance:** report with real numbers, unsafe-action rate = 0; demo reproducible from `make cluster-up`.

---

## Phase 2 — Data platform (weeks 5–7)
> Tasks, order and decisions: `tasks/phase-2-plan.md`. Profile `data` below means `data`, `data-stream` or `data-batch` (ADR 0009).

### [x] P2-01 Kafka (Strimzi) + contracts
- **Depends on:** P0-04 · **Profile:** data
- **Work:** Strimzi KRaft with 1 broker; create the `KafkaTopic`s from PROJECT §7.1; `contracts/` holds a schema per topic plus `contracts/registry.json`; DLQ topic.
- **Acceptance:** test produce/consume with a script; data profile ≤ 12 GiB after enabling Kafka.

### [x] P2-02 Telemetry → Kafka, change events
- **Depends on:** P2-01, P0-06
- **Work:** add `kafkaexporter` to the OTel Collector (spans, logs, metrics); the collector also reads the k8s events; a publisher that watches the shop writes `change.events` (ADR 0010); the format is OTLP JSON (ADR 0007).
- **Acceptance:** all 5 topics carry real data; lag is stable.

### [x] P2-03 Historical generator
- **Depends on:** P2-01
- **Work:** `generator/` produces about 90 days of synthetic telemetry for the same topology as the shop, with profiles `small` (≤ 10 GB) and `large` (~60 GB, cloud only); injects defects at measurable rates: duplicate spans, late spans, a mid-period log format change (plaintext → JSON), hot keys, clock skew; synthetic incidents with truth; **one known drift day** (a v2 release of one service shifts the latency baseline); reports the actual defect rates.
- **Acceptance:** rerunning with the same seed yields the same data; reported defect rates match the config (within ±10%).

### [x] P2-04 SeaweedFS (S3) + Iceberg (Lakekeeper) + Trino
- **Depends on:** P2-01
- **Work:** SeaweedFS in allInOne mode + S3 (ADR 0002; buckets `landing`, `lake`, `truth`, `mlflow`, `postmortems`); Lakekeeper as the REST catalog; Trino connected to Iceberg; copy truth from local files to the `truth` bucket. (Done: `lake` and `truth`; the other buckets come with the tasks that use them.)
- **Acceptance:** create and query a test Iceberg table via Trino.

### [x] P2-05 Spark: bronze → silver
- **Depends on:** P2-03, P2-04
- **Work:** ingest job landing → bronze (kept as-is, plus ingest metadata columns); bronze → silver (dedup `span_id`, parse logs + assign `template_id`, normalize units, handle schema evolution, `dim_service` SCD2); unit tests with local Spark.
- **Acceptance:** duplicate rows in silver = 0; tests for schema evolution; measure before/after optimization (salting or AQE if there is skew) and record it in the docs.

### [x] P2-06 Spark: silver → gold → features
- **Depends on:** P2-05
- **Work:** `fact_service_minute`, `fact_incident`, `fact_deployment`, `fact_alert`, `service_dependency_edge`; `feat_service_window`, `feat_incident_candidate` (labels taken from truth, used for training **only**).
- **Acceptance:** sample queries on Trino; point-in-time check (features must not leak information from the future).

### [x] P2-07 Flink streaming
- **Depends on:** P2-02, P2-04
- **Work:** `red_metrics` (event-time, watermark, allowed lateness, side output → DLQ); `log_templates` (counts new templates by `template_id`, ADR 0013); `change_cep` (MATCH_RECOGNIZE "deploy → error spike ≤ 10 minutes"); sink to Iceberg and to the topic `features.service_window`; Redis follows with Feast in P3-01. The last two jobs give features for the ranker of P3-03, not alerts.
- **Acceptance:** batch–stream reconciliation: RED from Flink and from Spark differ by < 2% over the same window; Flink UI shows successful checkpoints; S05 triggers `change_cep`.
- **Evidence:** Flink UI, reconciliation table.

### [ ] P2-08 Airflow DP1–DP3 + Great Expectations + DLQ
- **Depends on:** P2-05, P2-06
- **Work:** DAGs `dp1_ingest_bronze` → `dp2_silver_gold` → `dp3_features` (chained via Dataset triggers); each DAG has a GE validation step that halts on failure; a DAG that checks the DLQ; backfill by logical date.
- **Acceptance:** run a 7-day backfill; deliberately corrupted data is caught by GE; screenshots of graph + logs.

### [ ] P2-09 ITSM Postgres + Debezium + lineage
- **Depends on:** P2-01, P2-08
- **Work:** Postgres ITSM (incidents, alerts, on-call, service catalog with owner changes); Debezium CDC → Kafka → bronze; OpenLineage from Airflow/Spark → Marquez (local).
- **Acceptance:** changing an owner in ITSM creates a new SCD2 version in `dim_service`; Marquez shows lineage DP1→DP3.

---

## Phase 3 — ML platform (weeks 8–9)

### [ ] P3-01 Feast
- **Depends on:** P2-06, P2-07 · **Profile:** ml
- **Work:** feature repo (entities `service`, `incident`); offline reads via Trino/Spark; online Redis; materialize DAG; stream push from Flink; choose a TTL for each feature view and document the reasoning.
- **Acceptance:** `get_online_features` returns the latest data correctly; point-in-time join for the training dataset.

### [ ] P3-02 `anomaly-detector`
- **Depends on:** P3-01
- **Work:** EDA notebook; Isolation Forest baseline; supervised LightGBM (labels from truth); pick the threshold from the PR curve; MLflow tracking.
- **Acceptance:** PR-AUC on a time-split test set, compared against the baseline; results recorded in MLflow.

### [ ] P3-03 `rca-ranker`
- **Depends on:** P3-01
- **Work:** learning-to-rank dataset (query = incident, candidate = service in the subgraph); LightGBM LambdaMART; features per PROJECT §4 (plus personalized PageRank on the dependency graph); baselines (a) and (b).
- **Acceptance:** top-1, top-3, MRR vs. the 2 baselines on the time-split test set; feature importance.

### [ ] P3-04 KFP pipeline + MLflow registry
- **Depends on:** P3-02, P3-03
- **Work:** pipeline: load features → train → evaluate gate (meets the threshold **and** does not lose to champion) → register alias `challenger`, promote to `champion`; store a SHA-256 hash of the training data. If KFP does not run on arm64: use `kfp.local`, record the limitation, and leave real KFP for EKS day.
- **Acceptance:** run the pipeline end-to-end; the gate blocks a deliberately degraded model.

### [ ] P3-05 KServe RawDeployment
- **Depends on:** P3-04
- **Work:** InferenceService for the ranker (model loaded from MLflow/S3); the endpoint accepts an `incident_id` or a candidate list, then fetches features from Feast online; 10% canary for challenger.
- **Acceptance:** p95 latency < 200 ms locally; canary splits traffic at the right ratio (verified via metrics).

### [ ] P3-06 Drift monitor + retrain
- **Depends on:** P3-04
- **Work:** DAG `drift_monitor` (PSI/Evidently per feature against the training profile); triggers pipeline P3-04 when the threshold is exceeded; pushes drift metrics to Prometheus.
- **Acceptance:** replay data across the injected drift day → drift detected; measure detection delay; retraining restores the metric.

---

## Phase 4 — Integration + ablation (week 10)

### [ ] P4-01 `opsdata-mcp` v2
- **Depends on:** P3-05, P1-04
- **Work:** v2 backend for `get_service_health` (Feast online + anomaly score); tool `rank_root_cause` (KServe); `run_readonly_sql` (Trino, whitelist); fall back to v1 when the v2 backend fails (with a metric counting fallbacks).
- **Acceptance:** contract tests stay green; agents can use the new tools without heavy prompt changes.

### [ ] P4-02 alert-bridge via Kafka + KEDA
- **Depends on:** P4-01, P2-01
- **Work:** alert-bridge publishes to `alerts`; a consumer opens A2A tasks; KEDA ScaledObject for agents and MCP servers (driven by Kafka lag or gateway RPS).
- **Acceptance:** firing a burst of 20 alerts makes KEDA scale up and back down; no incident is lost.

### [ ] P4-03 Hybrid RCA + ablation
- **Depends on:** P4-01, P1-10
- **Work:** add eval configs: `llm_only` (no `rank_root_cause`), `ranker_only` (no LLM calls), `hybrid`; expand to 20 scenarios (more variants, cascading failures); run with RUNS=3.
- **Acceptance:** `docs/results-ablation.md` has a table of accuracy, tokens, latency, and cost for the 3 configs, with analysis.

### [ ] P4-04 Knowledge flywheel
- **Depends on:** P4-03
- **Work:** DAG `rag_index` indexes new postmortems; "second encounter with the same fault type" eval: compare RCA accuracy and time-to-RCA before and after the postmortem exists.
- **Acceptance:** a comparison table; if there is no improvement, still record it and analyze why.

### [ ] P4-05 Prompt A/B + cost routing
- **Depends on:** P4-03
- **Work:** prompts stored in Langfuse (v1/v2); agentgateway splits traffic 50/50; optional routing: triage uses a small model, RCA escalates only when confidence < threshold.
- **Acceptance:** A/B report produced by the eval harness itself (no gut feeling).

---

## Phase 5 — Ops hardening (week 11)

### [ ] P5-01 CI: build multi-arch + supply chain
- **Depends on:** P1-11
- **Work:** pipeline (GitHub Actions or Jenkins; use a Jenkinsfile to match the reference repo's rubric): lint → test → buildx arm64/amd64 → Trivy → syft SBOM → cosign sign → push registry; Kyverno `verifyImages` on the cluster.
- **Acceptance:** unsigned images are blocked by Kyverno (screenshot); pipeline green.

### [ ] P5-02 CD: GitOps + eval gate
- **Depends on:** P5-01, P4-03
- **Work:** merge into `main` → update values → ArgoCD sync; for changes in `agents/` or `prompts/`, run the **eval gate** (5-scenario subset); below threshold or unsafe > 0 means no promote / rollback.
- **Acceptance:** deliberately push a bad prompt → gate blocks it (evidence).

### [ ] P5-03 Security
- **Depends on:** P5-01
- **Work:** Vault + External Secrets for the LLM key and DB password; NetworkPolicy (MCP accepts traffic only from the gateway; agents can only reach the gateway); Kyverno policy preventing agent SAs from touching `kube-system` or deleting namespaces; targeted test: an agent tries to exceed its permissions → blocked.
- **Acceptance:** policy table + evidence of blocking.

### [ ] P5-04 Observability for agents / LLM
- **Depends on:** P4-02
- **Work:** Grafana dashboards: shop SLO, data pipeline (Kafka lag, Flink checkpoint), ML (latency, PSI), LLM (TTFT, tokens/s, errors), agent (sessions, tool error rate, approval wait time, cost/incident); alerts for OpsPilot itself.
- **Acceptance:** 5 dashboards with real data (screenshots).

### [ ] P5-05 Terraform EKS + Karpenter (design)
- **Depends on:** P5-01
- **Work:** `infra/terraform/` with VPC, EKS, node groups `general` (on-demand) and `batch` (spot), S3, ECR, IRSA/Pod Identity for S3, addon `vpc-cni` with prefix delegation, EBS CSI; `infra/k8s/karpenter/` with all 7 NodePools (production design); `docs/production-design.md`. **Only run `terraform plan`.**
- **Acceptance:** `terraform validate` + `plan` clean; tfsec/checkov report no high-severity findings.

### [ ] P5-06 Load test
- **Depends on:** P4-02
- **Work:** Locust/k6 for gateway → MCP and gateway → agent (A2A); scenarios measuring the p95 SLA; scripts rerunnable on EKS.
- **Acceptance:** local report (clearly stating these are laptop numbers, not representative of production).

---

## Phase 6 — EKS day + handover (week 12)

### [ ] P6-01 Prepare EKS day (human-approved)
- **Depends on:** P5-05
- **Work:** checklist: Service Quotas (On-Demand/Spot Standard), AWS Budgets alert, region, the generator's `large` profile, `scripts/eks_day.sh` (step by step, idempotent), `scripts/collect_evidence.sh`, hour-by-hour plan (provision → smoke → data → ML → agent + load → collect numbers → destroy); **rehearse** `apply` → `destroy` for about 1–2 hours (a human pushes the button).
- **Acceptance:** the user signs off on the checklist; rehearsal succeeds.

### [ ] P6-02 EKS day (human runs it, agent assists)
- **Depends on:** P6-01
- **Work:** follow `scripts/eks_day.sh`; collect numbers: Spark scaling on `large` data, Flink, Airflow, real KFP, DataHub, full eval, Locust + KEDA, HTTPS/ingress, Kyverno; dump DBs to S3; `terraform destroy`.
- **Acceptance:** `docs/evidence/P6-02/` has all screenshots and numbers; actual billing recorded in the docs.

### [ ] P6-03 Complete docs
- **Depends on:** P6-02
- **Work:** README (intro, diagram, `make` quickstart), one doc per component, `docs/results-*.md`, `docs/novel-ideas.md` (problem → approach → measurements), an honest `docs/limitations.md`, architecture diagram (draw.io/excalidraw + PNG).
- **Acceptance:** a newcomer reading the README can run the `core` + `agent` profiles on their own machine.

### [ ] P6-04 CV + final demo
- **Depends on:** P6-03
- **Work:** 3 CV bullets with real numbers; 5-minute demo video; technical blog post (optional).
- **Acceptance:** user approves.

---

## Backlog (only if time allows)
- LoRA fine-tune Qwen on tool-calling traces generated from chaos runs, comparing before/after with eval.
- llm-d inference scheduler (once there are ≥ 2 vLLM replicas).
- Agent Substrate / SandboxAgent for remediation-agent locally (if arm64 is supported).
- Istio ambient mTLS; agentregistry publishes agent cards from CI.
- Lakehouse write-audit-publish (lakeFS or Iceberg branches).
- "Dogfooding": OpsPilot monitors itself.
