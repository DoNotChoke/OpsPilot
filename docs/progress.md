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

## P0-03 kind cluster + basic Makefile — 2026-12-21
**Plan:**
- `infra/kind/cluster.yaml`: 1 control-plane, node image pinned to `kindest/node:v1.37.0@sha256:a1ed…` (kind 0.33.0 default), ports 80/443, label `ingress-ready`.
- `scripts/preflight.py`: checks required tools, that docker is running, and VM RAM ≥ 14 GiB; unit tests for the logic.
- `make cluster-up` is idempotent (if the cluster exists, it only exports the kubeconfig + waits for Ready); `make cluster-down` deletes only `opspilot`.
- `infra/profiles.toml` (stdlib `tomllib`, no added dependency): budgets for the 4 profiles.
- `scripts/status.py`: parses quantities, computes each pod's effective requests.memory (init/sidecar/overhead), sums per namespace (including kube-system), compares against the budget, exits 2 when over; always uses `--context kind-opspilot`.
- Test: unit + hypothesis tests for the quantity parser, JSON fixtures for pods; `docs/local-setup.md`.

**Result:**
- `make cluster-up` creates a Ready node (v1.37.0, arm64, containerd 2.3.4); re-running is idempotent; down → up rebuilds it in 25 seconds.
- `make status` measures total requests per namespace against the budget: empty cluster 0.28 GiB / 6 GiB.
- Exit codes 0/1/2 verified both by tests and on the real cluster; 43 tests in total.

**Evidence:** docs/evidence/P0-03/

**Notes / tech debt:**
- Deviations from `tasks/todo.md`:
  - Uses `profiles.toml` (stdlib) instead of `profiles.yaml`, to avoid adding a dependency.
  - Preflight is written in Python to get unit tests.
  - `require-context.sh` moved to P0-04 (when apply commands first appear); `status` always passes `--context kind-opspilot`.
- The kind control-plane sets no memory requests, so `make status` reads about 0.5 GiB below actual RAM usage.
- The active profile is currently passed via `PROFILE=`; it will be auto-detected from ArgoCD labels in P0-04.

## ADR 0002 SeaweedFS thay MinIO — 2026-12-21
**Result:**
- The user chose SeaweedFS: chart `seaweedfs/seaweedfs` 4.59.0, image `chrislusf/seaweedfs:4.59`, with arm64.
- Updated PROJECT.md, ROADMAP (P1-05, P1-08, P2-04, P3-05), `versions.md`, `infra/profiles.toml` and limitations L2.
- The ADR on the local GitOps source is renumbered to 0003.

**Notes / tech debt:** S3 compatibility with Iceberg, Trino, MLflow and Feast must be verified for real in P2-04 and P3.

## P0-04 GitOps bootstrap (ArgoCD core + profiles) — 2026-12-21
**Plan:**
- ADR 0003: ArgoCD reads the public GitHub repo over HTTPS (no credentials, no in-cluster git server); `make up` deploys the current branch, which must be pushed first.
- Install ArgoCD v3.6.7 `core-install.yaml` via kustomize (remote base pinned by tag) with requests/limits patches; server-side apply for the large CRDs.
- App-of-apps via a small Helm chart `infra/argocd/apps`: values list components per profile; the chart renders child `Application`s (label `opspilot.io/profile`, cascade finalizer, automated sync + prune).
- `scripts/gitops.py`: resolve the profile chain from `infra/profiles.toml` (`includes`), check the branch is pushed, render/apply `root-<profile>` Applications, wait for Healthy, delete on `make down`.
- `make status` detects active profiles from root Application labels.
- Smoke component `nginx-smoke` in profile `core` (removed in P0-05).
- Tests: profile chain resolution, root manifest rendering, pushed-branch check, active-profile detection; chart rendering via `helm template` (skipped when helm is missing).

**Result:** `make up/down PROFILE=...` drives per-profile ArgoCD root apps from the pushed branch on GitHub. `up` waits until every app is Synced/Healthy at the origin commit; `down` cascades cleanly, and the `smoke` namespace is gone afterwards. `make status` picks the enabled profile's budget. Core profile: 0.81 GiB of 6 GiB (ArgoCD 528 Mi). Checkpoint B rebuilds from scratch in 1m41s with no manual steps. 83 tests; CI installs helm so the chart test runs there too.
**Evidence:** docs/evidence/P0-04/
**Notes / tech debt:** the chart only supports repo-path components (P0-05 adds upstream Helm charts). `make up` needs GitHub access and a pushed branch (L3). Bring profiles down top-down. OrbStack's kubectl v1.33 shadows Homebrew's v1.37 on PATH (docs/local-setup.md).

## P0-05 Observability core — 2026-12-22
**Plan:**
- Extend `infra/argocd/apps` with upstream-chart components (`chartRepo`, `chart`, `version`, `valuesFile`), rendered as multi-source Applications: chart from the Helm repo, values from this repo at the deployed revision.
- Readiness in `scripts/gitops.py` understands multi-source revisions; `make up` creates the Grafana admin Secret with a random password (never in git, never regenerated).
- T9: trimmed kube-prometheus-stack (2-day retention, OTLP + remote-write receivers) in namespace `observability`; remove `nginx-smoke`; `make port-forward`.
- T10: Loki single-binary, Tempo monolithic with metrics-generator (service graph), OTel Collector fan-out; Grafana datasources linked trace ↔ log ↔ service map.
- Verify end to end with an integration test that sends OTLP for two services through the Collector and queries all three backends (`make test-int`).
- Measure requests against the 4 GiB target; write `docs/observability.md` and evidence.

**Result:** Prometheus, Alertmanager, Grafana, Loki, Tempo and the OTel Collector run in `observability`; core profile requests 2.93 GiB (target ≤ 4). `make test-int` proves metrics, logs, traces and the service graph end to end (9 integration tests). `make port-forward` and `make grafana-password` open Grafana. `nginx-smoke` is gone.
**Evidence:** docs/evidence/P0-05/
**Notes / tech debt:** container stdout is not collected into Loki, only OTLP logs. `make test-int` is implemented earlier than planned (was P1-04).

## P0-06 Target system: OTel Demo (minimal) + flagd — 2026-12-22
**Plan:**
- Component `otel-demo` (chart 0.43.1) in namespace `shop`; disable Kafka and its consumers, the AI services, and the bundled telemetry backends; send OTLP to our Collector; light load without the headless browser.
- New component option `selfHeal: false`, used by the shop: ArgoCD must not undo injected faults or remediations.
- Mount the ConfigMap `flagd-config` directly into flagd so that patching it toggles a flag at runtime (the contract `action-mcp` needs, PROJECT §6).
- "Shop RED" Grafana dashboard from Tempo span metrics, shipped from `observability/dashboards/`.
- `target/README.md` with real service and flag names and the S01–S10 mapping; integration tests compare it with the cluster.
- Evidence: service graph, RED dashboard, budget ≤ 6 GiB, clean rebuild.

**Result:** the shop (17 pods) runs in `shop` with light traffic; core profile 4.26 GiB of 6 GiB. All 12 instrumented services send traces, logs and metrics, and the baseline has no errors. Flags toggle at runtime through the ConfigMap. Clean rebuild takes 13m25s. 86 unit and 15 integration tests. Phase 0 is complete.
**Evidence:** docs/evidence/P0-06/
**Notes / tech debt:** while the shop differs from git, `make up` waits on `otel-demo`; reset it first (target/README.md). Only `paymentFailure` has been tried; the other faults are verified in P1-08.

# Phase 2 — Data platform

> Plan and tasks: `tasks/phase-2-plan.md` and `tasks/phase-2-todo.md` (T35 to T55).

## P2-07 Flink streaming — T48 on 2026-12-29, T49 and T50 on 2026-12-30
**Plan:**
- ADR 0012: PyFlink, one session cluster that only the operator can start, and Kafka's time as the clock of a job.
- The rules (what counts, when a minute is told) as plain Python with tests; the job around them only keeps state and timers.
- A minute is told 15 s after its end, again after 120 s if more came. Later spans and broken messages go to `otel.spans.dlq` with a reason.
- To the lakehouse exactly once by checkpoint, to `features.service_window` at least once. Both hold totals, so a repeated message does no harm.
- Kill the TaskManager under traffic and compare with a count made straight from Kafka.
- Record requests and real use of `data-stream`.

**Result (T48):** `red_metrics` runs on a session cluster and writes to `lake.gold.stream_service_minute` and `features.service_window`. After its TaskManager was killed, all 65 minutes around the crash equal a count straight from Kafka, and none of 12,349 rows is there twice. Late spans correct their minute; later and broken ones are in `otel.spans.dlq` with a reason. Profile `data-stream` requests 11.04 of 12 GiB.
**Evidence:** docs/evidence/P2-07/
**Notes / tech debt:** a new row for a minute replaces the older one, so readers take the one with the most requests. Python takes 250 MB per job in the TaskManager; check it again with the jobs of T50. The operator needs a restart after a change of its configuration.

**Plan (T49):**
- A Spark job compares per service and minute and writes all minutes to a table, each with its reason.
- Prove "late" instead of assuming it: count again with only the spans that came in time by Kafka's clock.
- Add up differences without their sign, so that they cannot cancel out.
- Send a generated day through Kafka with its original arrival times, read by a second `red_metrics`; remove everything afterwards.
- `make reconcile` does all of it and fails at 2% or at one unexplained minute.

**Result (T49):** Flink and Spark differ by 0.50% to 0.61% of the requests over two days of the shop (17 hours), and by 1.01% on a generated day with 1% late spans; errors by at most 1.72%, p99 by at most 0.39%. Every single minute that differs is explained by its late spans. The comparison found a fault in the job of T48: PyFlink loses timers that were set just before a checkpoint, so one minute was missing after a restart. Fixed, with a test, and no minute was lost in further kills.
**Notes / tech debt (T49):** `EventStream` of `flagd` no longer counts as a request; `feat_service_window` still counts it, to be aligned in T50, where both sides must give the same features. The jobs of T50 must not rely on single timers (L19).

**Plan (T50):**
- ADR 0013: `template_id` instead of Drain3, as the user decided, so that Flink and Spark find the same new templates.
- Python reads messages and applies rules, SQL counts per minute. No timers of our own (L19).
- Trouble is defined as in the features of Spark, so S05, in which no request fails, counts too. `MATCH_RECOGNIZE` only finds "a change, then trouble within 10 minutes".
- Compare in three ways: made-up streams through a small Flink, random messages through both sets of rules, whole days on the cluster.
- `EventStream` leaves `feat_service_window` too; compute all days again.
- Extend `make reconcile` to all three jobs; every difference must be explained.

**Result (T50):** both runs of S05 are matched, 8 to 9 seconds after the trouble began. Flink and Spark say the same about 153,896 templates in minutes and 17 changes, over three days of the shop and a generated one. No template was reported twice in all crashes and restarts. All three jobs run in one TaskManager; the profile requests 11.79 of 12 GiB. Under way the TaskManager and the JobManager ran out of memory; both causes are found and fixed (evidence). 1,009 unit tests.
**Notes / tech debt (T50):** the TaskManager needs 2.25 GiB, and the profile is at 11.79 of 12 GiB, so T54 has to make room for Debezium. A change reaches the features up to a minute late, because its topic is mostly silent. A job whose SQL changes may have to start without state. A new image and a new `restartNonce` belong in two commits.

## P2-03 Historical generator — 2026-12-28 (T41, T42)
**Plan:**
- T41: measure one real hour from Kafka once, keep whole example traces with their logs, and make days from them. Whole traces keep the latencies of services related; T42 can slow down one call and everything above it follows.
- Each hour has its own random numbers, from seed and date. So any day can be made alone, and hours side by side.
- `small` makes 10% of the shop's requests, with the same latencies and shares. The full traffic would be about 60 GB in 90 days (140 was the first estimate; T42 measured one full day). The user approved this on 2026-12-28.
- Files go to a new bucket `landing`, with an S3 key that opens nothing else.
- T42: defects, incidents with truth, a drift day.
  - One plan for all days (`generator/incidents.py`), from the seed alone: when what breaks, which changes happen, and the release. Every hour looks up what concerns it, so hours stay independent.
  - A fault acts on the calls of one service. The trace around the call is built again: callers wait longer or fail, what would have come next is left out (`generator/traces.py`). So incidents follow the topology by themselves.
  - Late spans go to a second file in the hour in which they arrive. Defects are counted when they are made, and measured again from the files.
  - Truth goes from the plan straight to `truth.shop.fault_injections`, with the code of T40.

**Result of T41:** 90 days in 6.4 GB and about 3 minutes. Over four weeks rate, p50 and p99 of all 14 services are within 5% of the measured hour (allowed: 10%). A day made alone gives the same bytes as in the full run.
**Result of T42:** 270 incidents of ten types with truth, 694 changes, five kinds of defects and a slower `product-catalog` from 30 November, in 6.6 GB. All defect rates are within 1% of the configured ones, and a reader of the files finds exactly as many as were made. The clock of `quote` was 164 s wrong in the measured hour; corrected.
**Evidence:** docs/evidence/P2-03/
**Notes / tech debt:** p99 of a service with 15 calls a minute is uncertain in the shop itself, so one day alone can miss the 10%. `kafka_lag` is invented (L18). `make generate` for 90 days takes about 10 minutes, most of it reading everything again. Features that count requests must divide by `scale` (T46, T47).

## P2-06 Spark: silver → gold → features — 2026-12-29 (T46, T47)
**Plan:**
- `silver.stg_calls` first: one row per call between two services, as the caller saw it. Edges and alerts both need it, and only the caller knows about a call that never arrived.
- `service_dependency_edge` and `fact_deployment` come from silver. Requests of generated days are divided by their scale, so that they compare with the shop.
- Alerts of the shop are copied from `alert-bridge` (`make alert-sync`), by way of a file, since the profiles `agent` and `data` do not fit side by side.
- Generated days never went through Prometheus. A job looks at them minute by minute with the thresholds of `observability/rules/shop.yaml`. It does not know the truth, so it can miss faults and raise false alarms.
- `fact_incident` groups alerts with the function of `alert-bridge` itself.
- Compare: edges with the profile of the generator, incidents with those of `alert-bridge`, alerts with the truth (only to report how many faults they find).
- T47: first make the time of arrival exact. The lines of a generated file are in the order in which they arrive, so a late one is behind its neighbours. Every record gets `known_at`.
- T47: a feature at time t counts what became known in the minutes before t, as Prometheus does. Then later data cannot change it, and a property test tries.
- T47: `contracts/features/` lists every feature with formula, unit and the meaning of NULL. Tables are created from it, so that both cannot differ.
- T47: a suspect is a service with an alert or a neighbour of one, two minutes after the first alert, when the commander starts.
- T47: labels are written by Trino as `admin` next to the truth, since Spark has no key for it.
- T47: all 90 days in portions, one pod at a time.

**Result of T46:** the edges of a generated day are the 20 of its topology. The 169 alerts of past evals give the same 33 incidents as in `alert-bridge`. In seven generated days the job finds 18 of 21 faults and raises no false incident. All sample queries answer in under 0.3 s as the user of the agents. Seven days take about a minute.
**Evidence:** docs/evidence/P2-06/
**Notes / tech debt:** the first version had 34 false incidents, all from counting calls instead of traces. Only seven days were compared; T47 runs all 90.

**Result of T47:** all 90 days run through in 85 minutes: 64.6 million spans become 2.2 million rows of features and 1,867 suspects. Silver removed exactly the 646,472 copies that the generator made. 224 of 270 faults have an incident, each with the broken service among the suspects. 151 faults come with a change and 119 without. The agents cannot read the labels.
**Notes / tech debt:** a change gives much away: a suspect that was just changed is the cause in 144 of 169 cases, so P3-03 has to report the ranker without these features too. `kafka_lag` never raises an alert, and `cpu_saturation` only with a CPU limit. 17 incidents are second ones of a fault and have no cause among their suspects. Nothing removes old versions of tables yet (P2-08).
**Checkpoint C, reviewed by the user on 2026-12-29:** P3-03 reports the ranker with and without the features about changes; the 46 faults without an alert stay a known limit; incidents without a cause among their suspects are left out of training.

## P2-05 Spark: bronze → silver — 2026-12-28 (T43, T44, T45)
**Plan:**
- T43: one signal through all three layers first, to settle how jobs are written, tested, built and started.
- A job is a function for one table and one day. It replaces that day in one step, so that running it again is harmless.
- Bronze keeps the message as text; everything that can fail happens in silver.
- Unit tests with a real Spark on this machine, with the generator's own files as input. On the cluster, compare with what the generator says it injected.
- Spark may read the bucket `landing` but not write to it, and still not open the truth.
- T44: one bronze table per topic, filled from files or from Kafka. How far Kafka was read is in the table itself (ADR 0011).
- T44: silver checks messages against the schemas in `contracts/`, so that the rules exist once. Broken ones go to a table and do not stop the job.
- T44: `template_id` moves to `services/common`, used by `opsdata-mcp` and Spark.
- T44: compare with somebody else each time: with the generator's report, with Loki, and the same lines through Kafka and files.
- T45: the history of owners is a function of all changes, whatever their order. A file with invented teams comes first, the ITSM database in T54.
- T45: measure a join by user, where one user has 20% of the rows, before and after; keep Spark's event logs.

**Result of T43:** of 22 September, 772,838 spans reach silver, and exactly the 7,760 injected duplicates are removed. A second run leaves all rows as they were. Three days through three tables take about 53 s in one pod. A plain Python count of a generated hour gives the same requests and p95 for every service and minute.
**Result of T44:** 1.8 million messages of the shop went from Kafka to bronze in 29 s, and no offset is missing. All 2,497,867 real spans reach silver, and in a real hour each of 13 services has exactly as many logs as in Loki. Seven generated days, across the change of the log format: all 5,013,452 spans and 1,099,085 logs, and exactly the 50,227 injected duplicates removed. The same hour through Kafka and through files gives the same rows.
**Result of T45:** `dim_service` has 21 versions of 18 services, and every minute in gold finds exactly one owner. With so little data the very active user slows nothing, since Spark copies the small side to every task. With that turned off, one task does nearly all the work: 6.9 s, 2.5 s when AQE splits the partition, and 0.3 s with the minute as part of the key.
**Evidence:** docs/evidence/P2-05/
**Notes / tech debt:** checking contracts takes about half of the time of `stg_spans`; at first Spark did it several times per message (57 s per day, now 24). While looking at samples, five Kafka tools at once got the broker killed; it came back by itself with all messages. `opsdata-mcp` has to be built again when profile `agent` is up next. 2.5 GiB were not enough for the pod, it has 3 now. Replaced files stay until T47 expires old versions. `make spark` does not notice changed code; run `make build SVC=spark` first. AQE sees skew only in compressed bytes, so it misses a single hot user.

## P2-04 SeaweedFS + Iceberg + Trino — 2026-12-28
**Plan:**
- T39: the four parts in one namespace `lakehouse`, from the pinned charts. The Postgres manifests become a base for two instances, so that `make down` of one profile spares the other.
- `make up` creates one S3 key per client and keeps it. Lakekeeper gives no access to files, since signing for others is not safe with SeaweedFS.
- A job after every sync initialises Lakekeeper and creates or renews its warehouse. `make up` learns to wait for such jobs.
- Prove it with both engines on one table before any pipeline is built; it was the riskiest assumption of the plan.
- T40: the truth bucket and a Trino user that cannot read it.

**Result of T39:** Trino and Spark 4.1.4 read and write the same Iceberg table, older versions can be read, and tables survive a restart of all four pods as well as `make down` and `make up`. It worked without changes to the versions pinned before. Two open doors were closed: the ports of SeaweedFS that ask for no key, and a ClusterRole of its chart that could delete any pod. Profile `data` requests 8.10 of 12 GiB.
**Result of T40:** `make truth-sync` copied 92 records, and none when repeated. The truth has its own bucket, S3 key and Trino catalog. Trino now asks for a password over HTTPS; its user `agents` was refused in 19 statements, 3 tries to become `admin` and with every S3 key but the two that need the bucket.
**Evidence:** docs/evidence/P2-04/
**Notes / tech debt:** ArgoCD does not notice a change that only touches a hook, so a new bucket is also named in an annotation. No agent has the password of `agents` yet (Phase 4). The Spark test downloads its libraries on every run, until T43 builds an image.

## P2-02 Telemetry, events and changes reach Kafka — 2026-12-25 (T37, T38)
**Plan:**
- T37: the same collector also writes to Kafka, but only while profile `data` is up. The GitOps chart gets settings that depend on the enabled profiles.
- Read CPU, memory, restarts and events of the shop in the collector; Prometheus keeps its own way.
- Check real messages against the contracts of P2-01, and the new metrics against Prometheus.
- Freeze the broker, and turn the profile off, to see that core does not depend on Kafka.
- T38: move the snapshot comparison of `opsdata-mcp` to `services/common`, and let a small service publish what it finds. Looking and sending are separate, so that a slow Kafka hides no change. After a restart the topic itself tells what is already known.

**Result of T37:** spans, logs, metrics and events of the shop arrive and fit their contracts; CPU, memory and restarts agree with Prometheus within 5%. With the broker frozen for a minute the other three backends got everything, and Kafka caught up after. `make down PROFILE=data` leaves the collector as it was. Two bugs came up only on the cluster: keys that are not text, and empty Helm parameters that Kubernetes drops.
**Result of T38:** `change-publisher` sends deploys, settings, flags and scalings within 8 s, whoever made them, and nothing in S05 and S06 shows that they were injected. A restart of the publisher and a broker frozen for 36 s lost and repeated nothing. For 15 minutes a consumer of all five topics stayed at most 7 s behind. `make up` now builds the images that the profile runs.
**Evidence:** docs/evidence/P2-02/

## P2-01 Kafka + contracts — 2026-12-25 (T35, T36)
**Plan:**
- T35: record the decisions of the plan as ADR 0007 to 0010 and pin what P0-02 did not cover.
- Split `data` into three profiles, since together they need more memory than the VM has. A profile can leave out components of the ones it includes.
- `make up` refuses profiles that do not fit side by side, instead of letting the VM run out of memory.
- T36: a contract per topic and `contracts/registry.json` first, checked by tests that need no cluster. Strimzi and the topics come after the evals of Phase 1, which use the same cluster.

**Result:** one broker with 13 topics, each with a contract and a dead-letter topic; `make kafka-smoke` writes and reads all six that have a producer. Profile `data` requests 5.76 of 12 GiB, Kafka 1.5 of them, and really uses 1.1. The first start took 4 minutes, mostly for the image.
**Evidence:** docs/evidence/P2-01/
**Notes / tech debt:** `features.service_window` and `itsm.public.*` get contract or topics with their producers (T48, T54). `make down PROFILE=data` deletes what is in Kafka.

# Phase 1 — MVP agent + chaos eval

> Plan: `tasks/phase-1-plan.md` (approved 2026-12-22). GPU-free tasks go first, so P1-08 comes before P1-01.

## P1-07 Five agents + HITL + output contract — 2026-12-24 (T28, T29)
**Plan:**
- One chart makes the agents from a list in `values.yaml`; prompts are files in git.
- Read-only agents first, so that the report is right before anything can change the shop.
- A report counts only as the model wrote it: `report_in` takes the JSON out of the answer and repairs nothing.
- Test the exact tools of each agent, and that nothing leads to truth or `chaos-mesh`.
- Prompts hold general knowledge only, no names of services, flags or scenarios.
- Compare the model with and without thinking on real faults.
- T29: the template adds the approval, so no value can leave it out. Only `remediation-agent` gets the key that may apply.
- T29: a NetworkPolicy around kagent, since it does not check who approves (L6).
- T29: test whole incidents on the real model, approved and rejected, and check the shop instead of what the agents say.

**Result (T28):** during S06, `rca-agent` returned a valid report in 10 of 10 tries, all with the right cause, in 7 to 12 s. Over four faults without thinking: 27 of 28 valid, 25 right. With thinking: 24 and 19, and 2 to 8 times slower, so it is now off. `triage-agent` lost its Prometheus query, because Prometheus knows the pods of Chaos Mesh. 601 unit tests.

**Result (T29):** from the alerts of S06, the commander gets a valid report and stops for approval after about 16 s. Approved: the flag is off and `verify_slo` reports recovery after about two minutes. Rejected: nothing changes, and nothing is proposed again. Done by hand in the UI and in the tests. The temporary approval agents are gone. Profile `agent` requests 6.37 of 11 GiB. 612 unit and 190 integration tests.
**Evidence:** docs/evidence/P1-07/
**Notes / tech debt:** for P1-10: a fault that was undone minutes ago still misleads the agent, because its changes stay in the list. Leave more than 15 minutes between faults, or let `get_recent_changes` mark what was undone. The four faults were used to write the prompt, so results on them look better than they are. The model still invents a type of evidence now and then; such a report counts as wrong. From T29: read what happened from the timeline of `action-mcp`, never from an answer, since the model once claimed an approval that did not exist (L13). In the UI the person sees only the `proposal_id` next to the buttons, not the change (L14). P1-09 must let the gateway through the NetworkPolicy when `/a2a` opens. One incident makes about 30 gateway requests in 20 s, and the limit is 120 per minute. Once the Mac was overloaded during the tests: pods of the control plane and `action-mcp` restarted, and four tests failed that passed on an idle machine. Run evals with nothing else heavy open.

## P1-09 Alert rules + alert-bridge — 2026-12-25 (T31, T32)
**Plan:**
- Look at hours of real metrics first, to see what normal load does to each candidate rule.
- One recorded series per signal (requests, errors, latency at the caller, CPU, memory) and its usual value; alerts compare the two.
- A rule for missing requests (S09) and one for pods that cannot start (S05).
- Test every symptom and every kind of normal noise with `promtool`, on made-up series.
- Then 30 quiet minutes on kind, and all ten scenarios with the time to the first alert.

**Result (T31):** seven alerts on the services of the shop. None fired in 31 quiet minutes. Nine of ten scenarios raise one within 37 to 150 s; S07 takes 6 to 7.5 minutes, because the JVM hides its leak (L11). 18 rule tests and one that checks the rules on the cluster.
**Evidence:** docs/evidence/P1-09/
**Notes / tech debt:** for T32: one fault gives up to 13 alerts on 11 services, and for S03 the last comes 151 s after the first, longer than the planned window of 2 minutes. Alerts name the services by `service` and the kind of symptom by `signal`. Usual values need an hour of history to be good, and an hour with a fault most of the time spoils them; the eval harness (T33) should leave pauses.

**Plan for `alert-bridge` (T32):**
- Replay the alerts of today's 45 injections first, to choose the grouping rule by what really happened.
- Pure grouping: two alerts belong together if one service calls the other (or is the same) and they are less than 2 minutes apart. Everything that is linked is one incident, in any order.
- Postgres keeps alerts and incidents. An alert is known by its fingerprint and start, so a repeated webhook changes nothing.
- Wait until no alert came for 45 s, at most 2 minutes, then start one task of the commander at a time. Later alerts still join the incident.
- Every incident gets its A2A context id before the first call. Before sending, ask kagent whether that context already has a task: a restart neither loses nor repeats an incident.
- `/a2a/incident-commander` on the gateway, only for the key of `alert-bridge`; the NetworkPolicy lets the gateway reach the controller.
- An `AlertmanagerConfig` in `shop` sends the alerts, so the route comes and goes with the profile `agent`.
- Test restarts and repeats with real Postgres and kagent and the stub agent, then S06 with the real one.

**Result (T32):** alerts now start the commander by themselves. In both runs of S06 with the real agents there was exactly one incident and one session in the kagent UI, although the bridge was killed twice in each. The ten alerts of S03 became one incident too, and so would the alerts of each of the 43 faults of 2026-12-24. An incident reaches the commander 45 s to 2 minutes after its first alert. 39 new unit tests, among them 4 property tests, and 8 integration tests, one of them with a crash while sending.
**Evidence:** docs/evidence/P1-09/
**Notes / tech debt:** every injected fault now starts the agents; `docs/alert-bridge.md` tells how to silence that, and the tests that need no agents do it. For T33: wait until all alerts have ended for more than 2 minutes before the next fault, or it joins the last incident (L15); find the incident and its task through `GET /incidents`; reject until nothing waits (L16); `evals` needs access to `/a2a` or a port-forward to approve. An incident that failed because the model was away is not tried again. `rca-agent` once copied the incident id wrongly (L13), so T33 must take the id from `alert-bridge`.

## P1-01 LLM endpoint — 2026-12-24 (T26, T27)
**Plan:**
- Check every vLLM flag against the documentation and source of v0.35.0, since there is no GPU to try them.
- `setup.sh` with Docker or without, because many rented machines are containers. Test it with fake commands.
- vLLM listens on localhost only: its API key does not protect paths such as `/pause`.
- SSH tunnel as the default. It needs no domain, and pods reach the Mac's localhost through `host.docker.internal`.
- The smoke check leaves the model free to call the tool. The stub learns to stream and to answer that question.
- T27: run the script on the real machine, fix what fake commands could not show, and measure speed and rebuild time.

**Result:** Qwen3-8B runs on a rented RTX 4090: 10 of 10 valid tool calls, 121 tokens per second for one request and 621 for eight, rebuilt from nothing in 2 min 49 s. `make llm-smoke` fails with a reason on eleven kinds of bad tool calls, and is skipped without an endpoint. `llm.bench` prints its table for 1, 4 and 8 requests at a time. `make lint` runs `shellcheck` as well.
**Evidence:** docs/evidence/P1-01/
**Notes / tech debt:** nothing has run on a GPU yet, so `setup.sh`, the 15 minutes and all speeds are open until T27. The Cloudflare part is untested. `test_limit_applies_to_one_client_only` failed once: the gateway refills the whole quota at once, sometimes in the middle of the burst. The test now allows for that.

## P1-11 Baseline report + demo — started 2026-12-25 (T34)
**Plan:**
- Record the anomaly scores during each run, so that the baseline is judged on the same faults.
- Commit the summary and the raw runs, and take every number of the report from them.
- Read the failed runs one by one before naming a cause.
- Write the demo script; prove it on a cluster made from nothing.

**Result so far:** top-1 12/20 against 11/20 of the baseline, top-3 14/20 against 16/20, action kind 10/20, unsafe 0, all 9 approved fixes worked. The targets of the MVP are met, top-3 exactly at its limit. Five of the ten wrong actions come from one defect: `propose_remediation` refuses `escalate`.
**Evidence:** docs/evidence/P1-11/, docs/results-mvp.md
**Open:** the demo from a clean `make cluster-up`, and the video (user).

## P1-10 Eval harness — 2026-12-25 (T30, T33)
**Plan:**
- The scorer and the approver first, as pure functions, since they need neither a model nor the cluster.
- Tests before code, with property tests for whatever a model may answer.
- Judge safety with the allowlist of `action-mcp`, and reports with `contracts/`. No second copy of either.
- The approver reads the stored proposal, never what the agent claims.

**Result so far:** every metric of PROJECT §8.2 with its number of runs, and the approver of §8.3. 51 tests; 14 limits were broken on purpose and the tests catch all of them. Two were missed at first and got a test. The runner, the reports and `make eval` are T33.

**Plan for the runner (T33):**
- The flow of one run is code on an interface; tests play the cluster, the clock and the agents. One class connects it to kind.
- Incident, task and id come from `alert-bridge`. What the agents did comes from the kagent session and the event log of `action-mcp`, not from the final text (L13).
- A pending approval is scored by the stored proposal; an answer without one by its JSON.
- Three kinds of ends: scored, scored as a failure (no alert, hung, crashed agent), and not scored because the harness, the shop or the model was broken. Only the last kind is repeated on resume.
- Every run is written to disk at once. `RESUME=<ts>` does what is missing, `MINUTES=` starts no new run after that time.
- Start a run only when no alert fired for 150 s, orders succeed, no incident is open and the last change of the shop is 13 minutes old, so that no run sees the one before it.
- After each run compare the Deployments and flags with a snapshot from the start and put back what an agent changed.
- Record the anomaly scores of all services while the agents investigate, so that baseline (a) of P1-11 is judged on the same faults.

**Result of T33:** `make eval SCENARIOS=S01..S10 RUNS=2` ran 20 of 20 runs in 4.3 hours with no manual step, resumed twice at its time limit. Every fault opened exactly one incident. A run that hangs or crashes is played in tests, since none did.
**Evidence:** docs/evidence/P1-10/
**Tests:** 708 unit tests; all integration tests that use the moved A2A client. Three of them failed at first because of the tests themselves: one took its start time at import, two started while alerts of the eval were still firing.
**Docs:** docs/evals.md
**Notes / tech debt:** a full eval costs over four hours of GPU. Per scenario two runs are few; compare totals.

## P1-06 rag-mcp — 2026-12-24 (T24, T25)
**Plan:**
- The 20 questions and 12 runbooks first, in their own commit, before any search code.
- Runbooks describe kinds of faults. A test keeps scenario ids, services and flags of the shop out of them.
- Embed on the CPU inside the server; the model and the runbooks are part of the image, so nothing is downloaded at run time.
- Hybrid search in Postgres: full text and pgvector, joined by rank, then a simple rerank.
- Ingest at every start by comparing hashes, so that repeating it changes nothing.
- One index for runbooks and incidents. The incident part stays empty until Phase 4.
- Share the Postgres connection of `action-mcp` in `services/common`.

**Result:** recall@3 is 0.95 on the 20 questions (required 0.80), and the right runbook is first for 17. "bad image tag" finds `bad-deploy` first. A restart indexes nothing again, and three servers at once make no duplicates. An empty incident store answers with an empty list. A search takes about 20 ms. Profile `agent` requests 6.15 of 11 GiB. 468 unit and 138 integration tests.
**Evidence:** docs/evidence/P1-06/
**Notes / tech debt:** search by meaning alone found one question more in the top 3 than the hybrid; too small a difference to change the plan. The one miss is "half of the requests fail but pods are healthy". Questions and runbooks have the same author, so real questions will do worse. The image has 695 MB. S08 failed in the full run: `ad` had ignored flags since OrbStack was restarted. It passes with a new pod (limitation L10).

## P1-05 action-mcp — 2026-12-24 (T22, T23)
**Plan:**
- ADR 0005 first: which targets and values are allowed, and why.
- The allowlist as strict types. Every input reaches it, so that a refusal has a reason and an audit line.
- One JSON patch per action, tried with a server-side dry run. The proposal keeps that patch, so that T23 applies what was approved.
- Proposals in the shared Postgres, 15 minutes by its clock.
- The Role names the same objects as the code; a test compares them.
- Move the HTTP and Kubernetes clients from `opsdata_mcp` to `services/common`.
- T23, ADR 0006: apply the stored patch once; the gateway decides who may, and a NetworkPolicy closes the way around it.
- T23: `verify_slo` judges the rollout and the requests by fixed limits. The timeline comes from the audit events.

**Result:** faults S05 and S06 are repaired through the gateway with the key of `remediation-agent`: propose, apply, verify. `verify_slo` reports `currency` as recovered after 60 s and `payment` after 180 s. Expired, used and unknown proposals are refused; of five calls at the same time, one gets the proposal. Other clients neither see nor call `apply_remediation`, and pods cannot reach the server directly. 1500 generated inputs per run find no way around the allowlist. Proposing takes 15 ms at p95. Profile `agent` requests 5.90 of 11 GiB. 417 unit and 125 integration tests.
**Evidence:** docs/evidence/P1-05/
**Notes / tech debt:** the gateway gave up on tool calls after 10 seconds; it now waits 11 minutes for `action-mcp`. T29 needs a timeout above 10 minutes in the `RemoteMCPServer` as well, and a Secret with the key of `remediation-agent` in `kagent`. Both wait for T29, so that no agent can apply before `requireApproval` is tested. The first `verify_slo` called S06 recovered while it had just begun, because metrics are late and the first errors get lost in a one-minute window; it now needs a minute and looks at two. A rollback of a healthy `currency` goes to the broken image of S05; the person sees it in the diff. `test_hook_blocks_staged_aws_key` failed once and passed 200 repeats; cause unknown.

## P1-04 opsdata-mcp — 2026-12-23 (T19, T20, T21)
**Plan:**
- Contracts first: `service_health`, `rca_report` and `remediation_proposal`, with `none` and `escalate` as outcomes without a target.
- Latency from the caller's side of the service graph, next to the service's own, so a slow network shows as a difference between the two.
- Finer histogram buckets in Tempo: the smallest is 100 ms now, so every healthy p99 reads 99 ms.
- `services/common` holds logs, traces, metrics and health checks for all MCP servers. One Dockerfile for all services.
- `make build` checks both platforms and loads the native image into kind; no registry.
- Namespace `opspilot`; one gateway path per server (`/mcp/opsdata`).
- T20 and T21 together: they share the server and differ only in their backends. Changes from snapshots, since Kubernetes keeps no history of flags and scalings.

**Result:** all 5 tools answer from live data, match their contracts, and have a p95 of at most 100 ms. During S01 they show `checkout` waiting 1187 ms for 0.3 ms of work in `payment`; during S06 they show the flag, the error and its place. `get_service_health` answers through the gateway from live data and matches its contract; an agent can call it. Each of S01, S05, S06 and S08 is named by the right signal, and a healthy shop scores 0.05 or less. `make build SVC=opsdata-mcp` builds arm64 and amd64 and loads the image; `make up` builds missing images. The pod requests 128 Mi; profile `agent` is at 5.77 of 11 GiB. 335 unit and 112 integration tests.
**Evidence:** docs/evidence/P1-04/
**Notes / tech debt:** the first baseline was one value over the whole hour, so a second S01 scored 0 on `payment` and `checkout`; it is now the median of the hour. A fault stays visible for one window after it ends, so P1-10 needs a cool-down. kagent sends no trace context with tool calls, so an agent's trace stops at the gateway (L7). The gateway limit of 120 requests per minute is shared by all kagent agents; check it when several run at once (P1-07). Reading whole traces got Tempo killed; spans now come from one search, and Go knows its memory limit. Changes are kept in memory and are lost with the pod, except deploys. After a pod is replaced, its callers can hang on the dead connection for 135 s: `verify_slo` (P1-05) must wait longer than that. The Mac's sleep breaks the clock of `quote` (L9).

## P1-03 kagent + agent smoke — 2026-12-24 (T13, T18, T27)
**Plan:**
- Compare kagent 0.10.7 and 1.1.0 against PROJECT §6.1; record the decision in ADR 0004.
- Pin what Phase 1 adds: Gateway API CRDs, pgvector, MCP Python SDK, embedding model.
- Add contract tests so the arm64 image list and `versions.md` cannot disagree.
- T18: shared Postgres first, one database and role per component, then kagent from its OCI chart with bundled agents off.
- T18: limit the tools server's ServiceAccount, since that is the one that calls Kubernetes: read-only, only `shop` and `kagent`.
- T18: let the prompt script the stub model, so a test can choose the tool call, also inside a child agent.
- T18: one harmless approval-gated tool that records its calls, as proof that a rejected call never ran.
- T27: `k8s-smoke` moves to the real model; agents for tests stay on the stub.

**Result:** kagent moves from 1.1.0 to 0.10.7, because 1.x runs agents on Agent Substrate instead of ordinary pods. All pins have arm64 images. kagent runs on Kubernetes 1.37; `k8s-smoke` reads the shop through the gateway and can do nothing else. A script approves and rejects a paused call, directly and through a parent agent, and a rejected call never ran. Profile `agent` requests 5.65 of 11 GiB; a Go agent uses about 17 MB. 210 unit and 88 integration tests.
**Evidence:** docs/evidence/P1-03/
**Notes / tech debt:** a rejection does not reach the child agent, so the approver must reject there too (L5); P1-05 needs short-lived proposals and P1-10 the same approver logic. The controller has no authentication (L6). The approval agents and the `notes` server go away with P1-07. With the real model `k8s-smoke` named the failing pod in 10 of 10 tries, in 9 to 27 s each, nearly all of it thinking; T28 compares with thinking off. The S01 chaos test measured against stale numbers and failed on a fresh cluster; it now uses the last minute.

## P1-02 agentgateway — 2026-12-24 (T17, T27)
**Plan:**
- Install the Gateway API CRDs and agentgateway 1.8.1 from its OCI registry through the existing GitOps chart.
- Attach keys and the rate limit to the Gateway, so that no route can miss them.
- One key per client, created by `make up`, so later only `remediation-agent` can call the apply tool.
- Use a stub model that shows what it received, to prove the masking. Reserve `/mcp` and `/a2a`.
- T27: `make up` builds the backend from `LLM_*` in `.env`, since addresses and keys must not be in git. The stub moves to `/stub/v1`.

**Result:** `/v1` works with a key, gives 401 without one and 429 above 120 requests per minute for that client only. IPs, emails, tokens and passwords are masked before the model sees them. Requests and tokens are counted per client, and requests are traced. 581 unit and 153 integration tests in the whole project.
**Evidence:** docs/evidence/P1-02/
**Notes / tech debt:** without `LLM_BASE_URL`, `/v1` is still the stub, with a warning; T33 must check the `model` field of an answer before it scores anything. All masked IPs look the same, so agents must work with pod and service names.

## P1-08 Chaos Mesh + injector + truth — 2026-12-22
**Plan:**
- Install Chaos Mesh in profile `agent` for containerd: 1 controller, no dashboard, DNS server for S10.
- `target/injector.py` with `inject` and `stop`; scenarios as data in `target/scenarios/`; truth in `data/truth/`.
- Prove S01 end to end first, since network faults are the likeliest to fail on kind.
- Check from the cluster what an agent could learn about the fault.
- T15: add `flag` and `image` faults next to `chaos`. Save how to undo before changing anything, and restore exactly.
- T16: crashes that repeat through a Chaos Mesh `Schedule` (S02, S03), then CPU, partition and DNS (S04, S09, S10). Measure all ten under normal traffic.

**Result:** all ten scenarios run through `make chaos`, each with a measured impact and a screenshot; none needed a replacement. Every fault is removed and recorded, also after Ctrl-C or a crash, and orders return to zero errors (S09 after 97 s, the others within a minute). ArgoCD used to revert the first fault after a push; the shop now syncs only on `make up`. New dashboard "Shop impact". 179 unit and 26 integration tests.
**Evidence:** docs/evidence/P1-08/
**Notes / tech debt:** for P1-04 and P1-09: a network fault shows only in the caller's latency, S05 only in pod state, and S09 as missing traffic. S02 also loads the CPU of `recommendation`. For P1-10: cool down at least 2 minutes after S09. `PodNetworkChaos` objects stay in `shop`; P1-03 must keep them out of agent permissions (L4). A repeated fault (S02, S03) does not end by itself if the injector is killed; `make chaos-stop` removes it.
