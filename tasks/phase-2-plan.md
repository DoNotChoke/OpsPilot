# Implementation Plan: Phase 2 — Data platform

> **Status: approved by the user on 2026-12-25.** Source spec: `ROADMAP.md` P2-01 → P2-09, `PROJECT.md` §4, §5.2, §7, §9.1.
> Task details and acceptance criteria: `tasks/phase-2-todo.md`. Written on 2026-12-25, before P1-10 and P1-11 were closed.

## Overview
Phase 2 gives the platform a memory. Telemetry of the shop flows into Kafka, 90 days of synthetic history are generated next to it, and both end up in the same Iceberg tables: bronze, silver, gold, features. Spark works in batches, Flink on the stream, Airflow runs the batches, and data quality checks can stop them. It ends with features and labels that Phase 3 can train on, and with a proof that batch and stream agree.

Nothing here needs the GPU, so the rented machine can be stopped after P1-11.

## What planning turned up
1. **The profile `data` does not fit as designed.** With everything PROJECT §9.1 lists, it needs about 16.3 GiB of requests (table below). The budget is 12, and the VM has 15.7. Stream and batch have to run at different times.
2. **Not every signal passes the collector.** Restarts, CPU and memory limits come from Prometheus scraping the kubelet and kube-state-metrics. `otel.metrics` would lack them, and with them the features for S02, S03, S04 and S08.
3. **Nobody moves Kafka data to bronze.** ROADMAP describes landing → bronze only for generated files. Real and synthetic data need one path, or they will differ in small ways that a model learns.
4. **The injector must not publish `change.events`** (P2-02 says it does). It knows the truth, and it would miss changes made by agents and people. `opsdata-mcp` already sees every change by comparing snapshots.
5. **Labels can leak.** `feat_incident_candidate` and `fact_incident` hold the truth, and in Phase 4 agents get SQL on the same Trino.
6. **`otel.logs` and `otel.metrics` cannot be keyed by service.** The Kafka exporter offers a hash of all resource attributes, which includes the pod.
7. **Versions:** the newest Spark is 4.3, but Iceberg 1.12 supports Spark up to 4.1. Flink 2.3 is supported by Iceberg, the Kafka connector and the operator. The official Marquez image exists only for amd64, and its last release is from March 2025.
8. **Strimzi cannot build a Debezium image here.** Its `build` needs a registry, and there is none locally. `make build` can do it.
9. **`agent` and `data` cannot run together.** So a chaos scenario and Kafka are never up at once, except S05 to S08, which need no Chaos Mesh. That is enough for P2-07, which asks for S05.
10. **Nobody uses the results of `log_templates` and `change_cep`.** ROADMAP builds them in P2-07, but Phases 3 and 4 never mention them.

## Architecture decisions
Items marked **[accepted]** changed PROJECT.md or ROADMAP.md (ADR 0007 to 0010).

- **[accepted] Split `data` into three profiles.** `data` is the lakehouse and Kafka; `data-stream` adds Flink and Debezium; `data-batch` adds Airflow and Spark. Only one of the last two is up at a time. The alternative is to switch off parts of the shop and of the observability stack, but the stream needs both.
- **[accepted] Spark without its operator.** Airflow starts one pod per job with `spark-submit --master local[4]`. For at most 10 GB one process is enough, and it saves the operator and the executors. On EKS the same command gets `--master k8s://`. Pin Spark 4.1.4 with Iceberg 1.12.0.
- **[accepted] `change.events` come from an observer, not from the injector.** The snapshot comparison of `opsdata-mcp` moves to `services/common`, and a small publisher uses it.
- **[accepted] Redis waits for Phase 3.** P2-07 wants Flink to write there, but only Feast (P3-01) defines the keys. Until then Flink writes to Iceberg and to the topic `features.service_window`.
- **[accepted] Lineage.** Recommended: the official Marquez image under emulation, only while lineage is checked. Alternatives: build it for arm64 ourselves, or a third-party arm64 image. If it does not run, build it.
- **OTLP as JSON on Kafka** (ADR). Larger than protobuf, but Spark and Flink SQL can read it without generated code. The shop makes about 33 KB of spans per second.
- **One raw format.** The generator writes the same OTLP JSON that the collector writes to Kafka. One parser serves both. A column `source` (`shop`, `generator`) tells them apart.
- **Spark reads Kafka itself**, up to the newest message, and goes on there the next time (ADR 0011; the first idea was a stream with `availableNow`). So bronze needs no extra component, and Flink stays independent of it. That independence makes the comparison of the two meaningful.
- **The truth gets its own bucket, S3 key and Iceberg namespace.** Trino has a user for agents that cannot see it, tested in the task that creates it. The injector keeps writing its local file, because evals run in profile `agent` without the lakehouse; a copy goes to the bucket.
- **A Postgres of its own** for the data profiles (Lakekeeper, Airflow, ITSM), so that `make down` of one profile never touches the other, and only this one needs logical replication.
- **Great Expectations checks through Trino**, which it supports directly. So it does not depend on the Spark version.
- **One deterministic `template_id`** for logs everywhere: the hash of the text without its variable parts, as `opsdata-mcp` does today. Drain3 was meant only to decide whether a template is new; T50 does without it (ADR 0013). Its cluster numbers depend on the order of the logs, so batch and stream would never agree on them.

- **[accepted 2026-12-25] `log_templates` and `change_cep` become features of the ranker** (P3-03): a service that was just changed, or that suddenly logs something new, is a stronger suspect. Spark computes both for the history, Flink for the present, by the same definition. Neither raises an alert: detection stays with Prometheus, Alertmanager and `alert-bridge`.

## Dependency graph
```
T35 decisions, pins, profiles
 ├── T36 Kafka + contracts (P2-01)
 │    ├── T37 telemetry -> Kafka ── T38 change events (P2-02) ──────────────┐
 │    └── T41 generator: healthy days ── T42 defects, incidents, drift (P2-03)
 └── T39 S3 + catalog + Trino ── T40 truth bucket, access (P2-04)          │
              │                                                             │
              └── T43 thin slice: spans to gold ◄── T41                     │
                    ├── T44 all signals, Kafka -> bronze ◄── T37            │
                    │     └── T45 SCD2, skew (P2-05)                        │
                    │           └── T46 facts ── T47 features (P2-06) ◄─ T42│
                    ├── T48 Flink red_metrics ◄─────────────────────────────┤
                    │     └── T49 batch = stream ── T50 templates, CEP (P2-07)
                    └── T51 Airflow DP1 ── T52 DP2 + DP3 + GE ── T53 backfill (P2-08)
                                                    └── T54 ITSM + CDC ── T55 lineage (P2-09)
```
After T43, tables (T44–T47) and `red_metrics` (T48) are independent. T50 also needs T47, because both sides must give the same features. T36 and T39 can be built in parallel, as can T41.

## Task list

### Phase A — Foundation
- [x] T35: ADRs, versions and three data profiles (S)
- [x] T36: Kafka with topics and contracts → closes **P2-01** (M)
- [x] T37: spans, logs, metrics and Kubernetes events reach Kafka (M)
- [x] T38: changes reach Kafka without knowing the truth → closes **P2-02** (S)
- [x] T39: an Iceberg table is written and read through Trino (M)
- [x] T40: truth bucket that agents cannot read → closes **P2-04** (S)

### Checkpoint A — the riskiest assumptions are settled
- [ ] Every profile is within 12 GiB, also in real use of the VM. `data`: 8.10 GiB requested, 7.6 of 15.7 used. `data-stream`: 11.04 GiB requested with Flink, 10.0 used. Still open: Debezium in it, and `data-batch` is an estimate until Flink and Airflow run
- [x] Five topics carry real data; SeaweedFS works with Iceberg and Trino
- [x] User review (2026-12-28)

### Phase B — History
- [x] T41: the generator makes healthy days that look like the shop (M)
- [x] T42: defects, incidents with truth and a drift day → closes **P2-03** (M)

### Phase C — Lakehouse
- [x] T43: thin slice, spans from landing to a gold table in Trino (M)
- [x] T44: all signals, from files and from Kafka (M)
- [x] T45: service history (SCD2) and skew → closes **P2-05** (M)
- [x] T46: facts and dependency edges (M)
- [x] T47: features and labels without a look into the future → closes **P2-06** (M)

### Checkpoint C — data that Phase 3 can use
- [x] The counts of defects injected by the generator match what silver removed
- [x] Point-in-time test passes
- [x] User review

### Phase D — Streaming
- [x] T48: `red_metrics` runs with checkpoints and a dead-letter topic (M)
- [x] T49: batch and stream differ by less than 2% (S)
- [x] T50: `log_templates` and `change_cep` as features, S05 is matched → closes **P2-07** (M)

### Phase E — Orchestration and governance
- [ ] T51: Airflow runs DP1 (M)
- [ ] T52: DP2 and DP3 with checks that stop bad data (M)
- [ ] T53: backfill of 7 days and the DLQ check → closes **P2-08** (S)
- [ ] T54: a new owner in ITSM reaches `dim_service` (M)
- [ ] T55: lineage from DP1 to DP3 → closes **P2-09** (S)

### Checkpoint E — Phase 2 complete
- [ ] All acceptance criteria of P2-01 to P2-09 have evidence
- [ ] User review before Phase 3

## RAM estimate
Requests in MiB. Core is measured, everything else is an estimate until its task measures it.

| Part | All at once | `data` | `data-stream` | `data-batch` |
|---|---|---|---|---|
| Core (measured 2026-12-25) | 4358 | 4358 | 4358 | 4358 |
| Strimzi operator, topic operator | 512 | 512 | 512 | 512 |
| Kafka, 1 broker | 1024 | 1024 | 1024 | 1024 |
| SeaweedFS, all in one | 384 | 384 | 384 | 384 |
| Lakekeeper, Postgres | 384 | 384 | 384 | 384 |
| Trino, single node | 1536 | 1536 | 1536 | 1536 |
| Flink: operator, 1 JobManager, 1 TaskManager with all jobs | 2816 | - | 2816 | - |
| Debezium (Kafka Connect) | 768 | - | 768 | - |
| Airflow (scheduler, API, DAG processor, triggerer) | 1792 | - | - | 1792 |
| Spark, one job at a time | 2560 | - | - | 2560 |
| Marquez, only for T55 | 512 | - | - | (512) |
| **Total** | **≈ 16.3 GiB** | **≈ 8.0 GiB** | **≈ 11.5 GiB** | **≈ 12.3 GiB** |

`data-batch` is still 0.3 GiB over. It needs no live shop (1356 MiB), since bronze reads what is already in Kafka or in files. So T35 lets a profile leave out components of core, which brings it to about 10.9 GiB, or 11.4 with Marquez. T35 measures the empty core first; if the estimates are wrong, the split changes.

## Risks and mitigations
| Risk | Level | Mitigation |
|---|---|---|
| Real memory use is higher than the requests, and the VM starts to kill pods | High | JVM heaps are set explicitly; T36, T39 and T48 record real use next to requests |
| SeaweedFS lacks something Iceberg, Spark or Trino needs | High | T39 comes before any pipeline and writes from both engines. After 3 failed attempts, stop and ask |
| Synthetic data is too easy, so models look better than they are | High | Copy distributions from the real shop; add defects and noise; report results on synthetic and real data separately in Phase 3 |
| Batch and stream disagree for good reasons (late data, time zones, dedup) | Med | Both use event time and the same rules for duplicates; T49 explains each difference instead of widening the limit |
| The features "changed" and "new log" give the answer away, because every synthetic fault comes with a change | High | T42 adds faults without a change and changes without a fault; Phase 3 reports the ranker with and without the two features |
| Real incidents are few, because `agent` and `data` do not run together | Med | Train on synthetic incidents. Every eval run leaves its truth, and S05 to S08 can run in `data-stream` |
| Labels reach an agent | High | Own bucket, key and namespace; a test logs in as the agents' Trino user and must fail to read them |
| PyFlink with Drain3 needs too much memory | Med | Drain3 only looks for new templates; if it does not fit, do that in SQL on `template_id` and record it |
| Drain3's last release is from 2022 | Low | Pure Python; pinned and covered by our own tests |
| Airflow 3.2.2 and its providers | Med | Pinned to the version the chart was tested with; T51 starts with one DAG |
| Switching profiles deletes data of Phase 1 | Med | T35 checks what `make down PROFILE=agent` removes. The volume of `action-mcp` with the postmortems is part of its chart, so they are copied first |

## Questions answered on 2026-12-25
The user accepted the recommendation for each.
1. Three data profiles instead of one?
2. Spark as one pod per job, without the Spark operator?
3. `change.events` from an observer instead of the injector?
4. Redis in Phase 3 instead of P2-07?
5. Marquez under emulation, or a build of our own?
