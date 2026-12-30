# TODO — Phase 2: Data platform

> Broken down from `ROADMAP.md` P2-01 → P2-09. Decisions, order, risks and checkpoints are in `tasks/phase-2-plan.md`. Approved on 2026-12-25.
> Numbering continues from Phase 1 (T13–T34). Each P2 item gets a `feat/P2-xx-<slug>` branch and follows CLAUDE.md §2.

**Definition of Done for every task** (CLAUDE.md §2):
- `make lint typecheck test` is green and new code has tests.
- Workloads have `resources.requests/limits`; the profile stays within 12 GiB.
- New images build for arm64 and amd64.
- Docs, evidence and `docs/progress.md` are updated. No secrets in git.
- Commands that change the cluster first check that the context is `kind-opspilot`.

---

## T35: ADRs, versions and three data profiles *(P2-01 prep)*
**Description:** Record the decisions of the plan, pin what is missing (Spark 4.1.4, Iceberg 1.12.0, Debezium 3.8, Drain3, Great Expectations, Marquez), and split `data` in `infra/profiles.toml`. A profile may leave out components of the profiles it includes.

**Acceptance criteria:**
- [x] ADRs for OTLP JSON, Spark without its operator, and the split of `data`
- [x] `make up PROFILE=data-batch` runs without the shop; `make up PROFILE=data` with it *(`data` on the cluster; `data-batch` on the rendered chart, since it has no component yet)*
- [x] `make status` uses the budget of 12 GiB for each of the three
- [x] It is known, and in `docs/gitops.md`, what `make down PROFILE=agent` deletes; postmortems are copied before the first switch *(done on 2026-12-25, 47 files)*

**Verification:**
- [x] `make lint test`, with tests for leaving out components
- [x] `make check-arm64` for all new images

**Depends on:** The user's answers to the open questions
**Files:** `docs/adr/0007-*.md` to `0009-*.md`, `infra/profiles.toml`, `scripts/gitops.py`, `versions.md`, `PROJECT.md`
**Size:** S

---

## T36: Kafka with topics and contracts *(closes P2-01)*
**Description:** Strimzi with one KRaft broker, the topics of PROJECT §7.1 as `KafkaTopic`, a JSON schema per topic, and `contracts/registry.json` that says which schema, key and dead-letter topic belong to a topic.

**Acceptance criteria:**
- [x] A script produces one valid message per topic and reads it back; an invalid one is refused by the contract check
- [x] The topics on the cluster and `registry.json` agree; a test compares them
- [x] Retention is limited by size, so that the disk cannot fill up
- [x] `make status` for `data` is within 12 GiB, and the real memory use is written down next to it

**Verification:**
- [x] Contract tests
- [x] Integration test: produce and consume from a pod

**Depends on:** T35
**Files:** `infra/k8s/kafka/`, `contracts/topics/`, `contracts/registry.json`, `infra/argocd/apps/values.yaml`
**Size:** M

---

## T37: Spans, logs, metrics and Kubernetes events reach Kafka *(P2-02)*
**Description:** Add the Kafka exporter to the collector, for the data profiles only. Add the receivers that profile `core` lacks: container CPU, memory and restarts of the shop (`kubeletstats`, `k8s_cluster`) and its events (`k8sobjects`).

**Acceptance criteria:**
- [x] `otel.spans` is keyed by trace id; the four topics carry data that fits their contracts
- [x] CPU, memory and restarts of `shop` are in `otel.metrics` and match Prometheus within 5%
- [x] Events come only from the namespace `shop`; nothing about `chaos-mesh` appears
- [x] Without Kafka (profiles `core` and `agent`) the collector works as before and drops nothing

**Verification:**
- [x] Integration test per topic
- [x] Stop the broker for a minute: Prometheus, Loki and Tempo keep getting data

**Depends on:** T36
**Files:** `observability/values/otel-collector.yaml`, a second values file for the data profiles, tests
**Size:** M

---

## T38: Changes reach Kafka without knowing the truth *(closes P2-02)*
**Description:** Move the snapshot comparison of `opsdata-mcp` to `services/common` and publish what it finds to `change.events`, keyed by target.

**Acceptance criteria:**
- [x] Deploy, scale, config and flag changes appear within 30 s, whoever made them
- [x] A test injects S05 and S06 and finds no scenario id, injection id or fault type in the messages
- [x] `get_recent_changes` answers as before; its tests pass unchanged
- [x] All five topics carry real data, and the lag of a test consumer stays level for 15 minutes

**Verification:**
- [x] Unit tests move with the code
- [x] Integration test with S05

**Depends on:** T37
**Files:** `services/common/changes.py`, `services/change_publisher/`, `services/opsdata_mcp/backends/changes.py`
**Size:** S

---

## T39: An Iceberg table is written and read through Trino *(P2-04)*
**Description:** SeaweedFS (all in one, S3 on), Lakekeeper as REST catalog, a Postgres for the data profiles, and Trino. The first proof that these parts work together, so it comes before any pipeline.

**Acceptance criteria:**
- [x] Trino creates a table in `lake`, inserts, updates one row and reads an older snapshot
- [x] Spark 4.1.4 reads and writes the same table
- [x] The data survives a restart of all four pods
- [x] Each part has its own key; keys are created by `make up` and are not in git

**Verification:**
- [x] Integration test through Trino
- [x] Real memory use of each pod is recorded

**Depends on:** T35
**Files:** `infra/k8s/lakehouse/`, `infra/argocd/apps/values.yaml`, `scripts/gitops.py`, `docs/lakehouse.md`
**Size:** M

---

## T40: Truth bucket that agents cannot read *(closes P2-04)*
**Description:** Copy finished truth records to the bucket `truth` and expose them as a table in their own catalog namespace. Create the Trino user that agents will get in Phase 4, without access to it.

**Acceptance criteria:**
- [x] The local file stays the source, so `make eval` works without the lakehouse; `make truth-sync` copies what is missing and can be repeated
- [x] The agents' user cannot list or read truth, neither in Trino nor with its S3 key
- [x] The existing test that no agent has a mount or tool for truth also covers S3 keys

**Verification:**
- [x] Integration test that tries to read as the agents' user

**Depends on:** T39
**Files:** `target/truth_sync.py`, `infra/k8s/lakehouse/`, `tests/integration/`, `Makefile`
**Size:** S

---

## Checkpoint A — the riskiest assumptions are settled
- [ ] Every profile is within 12 GiB, also in real use of the VM. `data`: 8.10 GiB requested, 7.6 of 15.7 used. `data-stream`: 11.79 GiB requested with Flink, 12.4 used. Still open: Debezium in it, and `data-batch` is an estimate until Flink and Airflow run
- [x] Five topics carry real data; SeaweedFS works with Iceberg, Spark and Trino
- [x] User review (2026-12-28)

---

## T41: The generator makes healthy days that look like the shop *(P2-03)*
**Description:** Topology, request rates, latencies, log texts and metrics are measured once in the real shop and stored as a profile. The generator writes OTLP JSON, in the same shape as the collector, one day at a time to `landing`.

**Acceptance criteria:**
- [x] The same seed gives the same bytes; one day can be made without the days before it
- [x] Every line fits the contracts of T36
- [x] For each service, rate and p50/p99 are within 10% of the measured profile (rate after `scale` is taken out)
- [x] The profile `small` stays at or below 10 GB for 90 days; estimated from one day, then measured

**Verification:**
- [x] Property tests for determinism and valid output
- [x] Compare one generated day with one real hour

**Depends on:** T36
**Files:** `generator/profile.py`, `generator/telemetry.py`, `generator/__main__.py`, tests
**Size:** M

---

## T42: Defects, incidents with truth and a drift day *(closes P2-03)*
**Description:** Add duplicate and late spans, a change of the log format halfway, hot keys and clock skew at configured rates; incidents of all ten fault types with truth and changes; and one release that shifts the latency of a service for good.

**Acceptance criteria:**
- [x] Measured defect rates are within 10% of the configured ones, and are written to a report
- [x] Incidents follow the topology: callers of the broken service suffer too; some changes are harmless and some faults come without a change, so that a change alone proves nothing
- [x] Truth goes to the truth bucket only; nothing in `landing` names an incident
- [x] `large` works for one day; all of it (about 60 GB) only runs on EKS

**Verification:**
- [x] Property tests for the rates
- [x] Report for 90 days in `docs/evidence/P2-03/`

**Depends on:** T41, T40
**Files:** `generator/defects.py`, `generator/incidents.py`, `generator/config.yaml`, `docs/generator.md`
**Size:** M

---

## T43: Thin slice: spans from landing to a gold table *(P2-05, P2-06)*
**Description:** One day of generated spans goes through `raw_spans`, `stg_spans` and `fact_service_minute`, and a query in Trino shows the RED values. It fixes how jobs are written, tested, built and started.

**Acceptance criteria:**
- [x] Running a job twice for the same day changes nothing
- [x] No duplicate `span_id` in silver; the number removed equals the number the generator injected (`defects/` in the bucket `landing`)
- [x] `make spark JOB=... DAY=...` starts a job on the cluster; its image is built for both platforms
- [x] Tests run with a local Spark, without the cluster

**Verification:**
- [x] Unit tests with small tables
- [x] Query in Trino, compared with the generator's report

**Depends on:** T39, T41 (T42 for the duplicates)
**Files:** `lakehouse/spark/`, `lakehouse/Dockerfile`, `Makefile`, tests
**Size:** M

---

## T44: All signals, from files and from Kafka *(P2-05)*
**Description:** Add logs, metrics, events and changes, and read Kafka until caught up. Logs before and after the change of format end up in the same columns.

**Acceptance criteria:**
- [x] The same data read once from a file and once from Kafka gives the same silver rows
- [x] Old and new log format are both parsed; a new optional field does not break a job
- [x] Rows that break a contract go to a dead-letter table with the reason, and are counted
- [x] `template_id` is the same as in `opsdata-mcp`; both use one function

**Verification:**
- [x] Tests for schema evolution
- [x] Run on 7 generated days and 1 real hour

**Depends on:** T43, T37
**Files:** `lakehouse/spark/bronze.py`, `lakehouse/spark/silver.py`, `services/common/templates.py`, tests
**Size:** M

---

## T45: Service history and skew *(closes P2-05)*
**Description:** `dim_service` keeps every version of a service with its owner (SCD2), first from a file. Measure how the hot keys slow a join, then fix it.

**Acceptance criteria:**
- [x] Each moment in time has exactly one version per service; changing an owner closes one and opens the next
- [x] Late and repeated changes give the same history as changes in order
- [x] Run time and largest partition before and after the fix are in the docs. If the size of the data makes no difference visible, that is what gets reported

**Verification:**
- [x] Property tests for the history
- [x] Spark event log of both runs in `docs/evidence/P2-05/`

**Depends on:** T44
**Files:** `lakehouse/spark/dim_service.py`, `docs/lakehouse.md`, tests
**Size:** M

---

## T46: Facts and dependency edges *(P2-06)*
**Description:** `fact_deployment`, `fact_alert`, `service_dependency_edge`, and `fact_incident`, which is built from alerts and not from truth.

**Acceptance criteria:**
- [x] The edges of a day equal the topology of the generator
- [x] The alerts of past evals are included, and their incidents match those of `alert-bridge`
- [x] No column in gold comes from truth; a test checks the lineage of the columns
- [x] Counts of requests from `generator` are divided by its `scale` (docs/generator.md)
- [x] Sample queries for each table are in the docs and answer in under 5 s

**Verification:**
- [x] Unit tests per table
- [x] Sample queries through Trino

**Depends on:** T45
**Files:** `lakehouse/spark/gold.py`, `lakehouse/queries/`, tests
**Size:** M

---

## T47: Features and labels without a look into the future *(closes P2-06)*
**Description:** `feat_service_window` for 5, 15 and 60 minutes, and `feat_incident_candidate` with one row per incident and suspect. Both get two features for the ranker of P3-03: time since the last change, with whether trouble followed it, and the number of new log templates. The labels are a separate table next to the truth.

**Acceptance criteria:**
- [x] A feature at time t uses only data that had arrived by t, including late data; a test adds later data and nothing changes
- [x] Labels join on incident and service, and the agents' Trino user cannot read them
- [x] The two features exist for all 90 days; the share of faults with and without a change is reported, so that Phase 3 knows how much they give away
- [x] Each feature is described: formula, window, unit, and what an empty value means
- [x] 90 days run through, with time and size recorded

**Verification:**
- [x] Property test for point in time
- [x] Sample queries on Trino

**Depends on:** T46, T42, T40
**Files:** `lakehouse/spark/features.py`, `contracts/features/`, `docs/features.md`, tests
**Size:** M

---

## Checkpoint C — data that Phase 3 can use
- [x] The counts of defects injected by the generator match what silver removed
- [x] Point-in-time test passes; agents cannot read labels
- [x] User review (2026-12-29)

---

## T48: `red_metrics` on Flink with checkpoints and a dead-letter topic *(P2-07)*
**Description:** The Flink operator and one session cluster. The job reads `otel.spans`, computes RED per service and minute in event time, and writes to Iceberg and to `features.service_window`.

**Acceptance criteria:**
- [x] After its TaskManager is killed, the job goes on from the last checkpoint, and no minute is counted twice or missing
- [x] Late spans within the limit correct their minute; later ones and broken ones go to `otel.spans.dlq`
- [x] `data-stream` stays within 12 GiB, with real use recorded
- [x] Flink's metrics are in Prometheus

**Verification:**
- [x] Tests on the time logic without a cluster
- [x] Kill test on kind; screenshot of the Flink UI

**Depends on:** T43, T37
**Files:** `streaming/flink/red_metrics/`, `streaming/Dockerfile`, `infra/k8s/flink/`, tests
**Size:** M

---

## T49: Batch and stream differ by less than 2% *(P2-07)*
**Description:** Compare RED from Flink with RED from Spark for the same hours, per service and minute.

**Acceptance criteria:**
- [x] Over 2 hours of real data and one replayed day with defects, rate, errors and p99 differ by less than 2% in total
- [x] Every larger difference of a single minute is listed with its reason
- [x] `make reconcile` repeats the comparison

**Verification:**
- [x] Table in `docs/evidence/P2-07/`

**Depends on:** T48, T44
**Files:** `lakehouse/spark/reconcile.py`, `Makefile`, `docs/streaming.md`
**Size:** S

---

## T50: New log templates and "deploy, then errors" *(closes P2-07)*
**Description:** `log_templates` counts templates per service and minute and reports new ones. Planned with Drain3, built on `template_id` (ADR 0013). `change_cep` finds a change that is followed by trouble within 10 minutes, with MATCH_RECOGNIZE. Both are features of a service, not alerts, and also go to `features.service_window`.

**Acceptance criteria:**
- [x] S05 raises a match for `currency`. No request fails in S05, so the pattern must also accept pods that cannot start
- [x] A deploy without errors gives no match, neither do errors without a deploy
- [x] A template that appears for the first time is reported once, not again after a restart
- [x] For the same hours, both features have the same values as those of Spark (T47); each difference is explained
- [x] All jobs run in one TaskManager within the budget

**Verification:**
- [x] Tests for the pattern with made-up streams
- [x] `make chaos SCENARIO=S05` in profile `data-stream`

**Depends on:** T49, T38, T47
**Files:** `streaming/flink/log_templates/`, `streaming/flink/change_cep/`, tests
**Size:** M

---

## Checkpoint D — streaming
- [ ] Batch and stream agree within 2%
- [ ] S05 is matched by `change_cep`, with the same features in batch and stream

---

## T51: Airflow runs DP1 *(P2-08)*
**Description:** Airflow 3.2.2 with the LocalExecutor and the Postgres of the data profiles. `dp1_ingest_bronze` starts the Spark job of T44 as a pod.

**Acceptance criteria:**
- [ ] A run for one day succeeds, and its logs can be read in the UI, also after the pod is gone
- [ ] DAGs come from git or from an image, never by hand
- [ ] Airflow may start pods only in its own namespace
- [ ] `data-batch` stays within 12 GiB while a Spark job runs

**Verification:**
- [ ] Test that every DAG loads and has no cycle
- [ ] Screenshot of graph and logs

**Depends on:** T44
**Files:** `orchestration/dags/`, `orchestration/values.yaml`, `infra/argocd/apps/values.yaml`, tests
**Size:** M

---

## T52: DP2 and DP3 with checks that stop bad data *(P2-08)*
**Description:** `dp2_silver_gold` and `dp3_features` start when the tables before them are updated. Great Expectations checks each layer through Trino.

**Acceptance criteria:**
- [ ] DP1 → DP2 → DP3 run by themselves after one start
- [ ] A deliberately broken day is stopped by the check, and the next layer keeps its old data
- [ ] The checks come from the contracts, not from a second list of rules
- [ ] The reason for a stop can be read in the log without opening another tool

**Verification:**
- [ ] Unit tests for the checks
- [ ] One good and one broken day in `docs/evidence/P2-08/`

**Depends on:** T51, T47
**Files:** `orchestration/dags/`, `governance/expectations/`, tests
**Size:** M

---

## T53: Backfill of 7 days and the dead-letter check *(closes P2-08)*
**Description:** Backfill by logical date, and a DAG that looks at the dead-letter topics and tables.

**Acceptance criteria:**
- [ ] A backfill of 7 days gives the same tables as 7 daily runs
- [ ] Repeating it changes nothing
- [ ] The DLQ check fails above a configured rate and names topic, reason and an example

**Verification:**
- [ ] Compare the tables of both ways
- [ ] Screenshots

**Depends on:** T52
**Files:** `orchestration/dags/dlq_check.py`, `docs/orchestration.md`, tests
**Size:** S

---

## T54: A new owner in ITSM reaches `dim_service` *(P2-09)*
**Description:** A small ITSM database (incidents, alerts, on-call, service catalog), Debezium in our own Connect image, and the step from its topics to bronze and `dim_service`.

**Acceptance criteria:**
- [ ] `UPDATE` of an owner gives a new version in `dim_service` after the next run, with the right time
- [ ] A restart of Connect loses and repeats nothing in silver
- [ ] If Connect is off for a long time, the replication slot cannot fill the disk
- [ ] Deleted rows close their version instead of disappearing

**Verification:**
- [ ] Integration test from the UPDATE to Trino

**Depends on:** T45, T52
**Files:** `infra/k8s/itsm/`, `streaming/connect/Dockerfile`, `lakehouse/spark/dim_service.py`, tests
**Size:** M

---

## T55: Lineage from DP1 to DP3 *(closes P2-09)*
**Description:** OpenLineage events of Airflow and Spark go to Marquez.

**Acceptance criteria:**
- [ ] Marquez shows the way from the raw tables to the features across the three DAGs
- [ ] A test on the events finds the same edges, without the UI
- [ ] If Marquez is off, the DAGs run as before

**Verification:**
- [ ] Screenshot in `docs/evidence/P2-09/`

**Depends on:** T53
**Files:** `governance/openlineage/`, `orchestration/values.yaml`, `docs/governance.md`
**Size:** S

---

## Checkpoint E — Phase 2 complete
- [ ] All acceptance criteria of P2-01 to P2-09 have evidence
- [ ] `make lint typecheck test test-int` is green
- [ ] User review before Phase 3
