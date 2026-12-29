# Streaming with Flink

Computes features of a service while the data arrives, so that a model can use them during an incident. Spark computes the same ones later for whole days (`docs/features.md`). Part of the profile `data-stream`, in the namespace `lakehouse`. Decisions: ADR 0012.

```
otel.spans (Kafka) ──► red_metrics ──► lake.gold.stream_service_minute (Iceberg)
                            │     └──► features.service_window (Kafka)
                            └────────► otel.spans.dlq (Kafka)
```
No agent talks to Flink. They will read the results: with SQL from the table (Phase 4) and as features of a model (Phase 3).

## Use
```bash
make up PROFILE=data-stream      # builds the image if it is missing
make build SVC=flink             # after a change of the code; then restart the pods, as below
kubectl -n lakehouse port-forward svc/flink-rest 8081:8081     # Flink's UI: http://localhost:8081
kubectl -n lakehouse get flinkdeployment,flinksessionjob
kubectl -n lakehouse delete pod -l app=flink                   # the jobs go on from their checkpoint
uv run pytest -m integration tests/integration/test_flink.py   # 8 minutes, kills the TaskManager
```

## `red_metrics`
Rate, errors and duration per service and minute, from the spans of kind `SERVER`.

**When is a minute told?** Its spans come over the following seconds, some much later:

| After the end of the minute | |
|---|---|
| 15 s | First row, `revision` 0. In the shop, 99.9% of the spans are there after 16 s |
| 120 s | Second row, `revision` 1, if more spans came. Then the minute is closed |
| Later | Its spans go to `otel.spans.dlq`, as do spans more than 2 minutes ahead of their minute, and messages that break the contract. `reason` says why |

- **The clock is Kafka's.** Each message has the time at which Kafka got it. Only that decides whether a span is late, and the job's time goes on with it, not with the clock on the wall. So a job that catches up on a day in ten minutes finds the same numbers as one that ran all day. If no message comes at all, the last minute waits.
- **Of several rows for a minute, the one with the most requests counts.** Each row is a total, not an addition.
- **A span counts once**, also if the collector sends it twice: the job keeps the ids until the minute is closed.
- Percentiles are computed as in Spark. The numbers of generated days are not here, since the generator writes files.

```sql
SELECT service, minute, max(requests) requests, max_by(errors, requests) errors, max_by(p95_ms, requests) p95_ms
FROM lake.gold.stream_service_minute WHERE day = DATE '2026-12-28' GROUP BY service, minute;
```

## After a crash
Every 60 seconds Flink saves a checkpoint in the bucket `flink`: how far it read in Kafka, and the spans of all open minutes.

| What dies | What happens |
|---|---|
| TaskManager | Kubernetes makes a new pod, and the jobs start from the last checkpoint. They read the messages since then again |
| JobManager | The same. It finds the jobs and the checkpoint through a ConfigMap (`high-availability`) |
| The whole cluster (`make down`) | Checkpoints are forgotten. The next one starts with the oldest message in Kafka and writes those minutes again; the rule above picks the complete row |

- **Table: exactly once.** Rows are written with the checkpoint that contains them, so they are visible up to a minute later.
- **Topic: at least once, at once.** A message can come twice. The newest one of a minute counts.

## Files
| File | |
|---|---|
| `streaming/flink/red_metrics/red.py` | The rules, plain Python: which spans count, percentiles. `tests/test_red_metrics.py` tests it without Flink |
| `streaming/flink/red_metrics/job.py` | The job around it: tables, state, timers |
| `services/common/contracts.py` | Checks messages against `contracts/`, shared with Spark |
| `streaming/Dockerfile` | Python 3.12 with Java and Flink from the official image; PyFlink is built from source, as it has no wheel for arm64 |
| `infra/k8s/flink/cluster.yaml` | JobManager, TaskManager, checkpoints, account |
| `infra/k8s/flink/jobs.yaml` | One `FlinkSessionJob` per job |
| `infra/k8s/flink/network.yaml` | Who may reach Flink |
| `infra/values/flink-operator.yaml` | The operator, which starts the cluster and hands it the jobs |

## Access
- **Flink has no login.** Who reaches port 8081 can run code with Flink's S3 key, so only the operator and Flink itself may, and you through `port-forward`.
- The S3 key opens the buckets `lake` and `flink`, not `truth`. Flink's account can write ConfigMaps, but neither start pods nor read Secrets.
- The operator takes jobs only from its own disk, not from the network.

## Metrics
In Prometheus, every 30 seconds. All carry `job_name`.

| Metric | |
|---|---|
| `flink_jobmanager_job_numberOfCompletedCheckpoints`, `..._numberOfFailedCheckpoints`, `..._lastCheckpointDuration` | Is the state safe? |
| `flink_jobmanager_job_numRestarts` | Crashes |
| `flink_taskmanager_job_task_operator_KafkaSourceReader_KafkaConsumer_records_lag_max` | Messages behind |
| `flink_taskmanager_job_task_operator_refused_messages` | Sent to the dead letters |
| `flink_taskmanager_job_task_operator_missed_spans` | Came in time for Kafka, but Flink had closed the minute. Only possible if a partition was silent for a minute; should be 0 |

## Local and EKS
| | Local | EKS |
|---|---|---|
| Pods | JobManager 1 GiB, one TaskManager 1.5 GiB with 3 slots, operator 448 MiB | One cluster per job, more TaskManagers |
| Checkpoints | SeaweedFS | S3 |
| Parallelism | 1 | Up to the partitions of the topic |

## Limitations
- The operator reads its configuration only when it starts: after a change, `kubectl -n flink-operator rollout restart deploy`.
- Each job with Python code has a Python process of about 250 MB in the TaskManager, next to Java.
