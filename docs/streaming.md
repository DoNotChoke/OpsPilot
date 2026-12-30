# Streaming with Flink

Computes features of a service while the data arrives, so that a model can use them during an incident. Spark computes the same ones later for whole days (`docs/features.md`). Part of the profile `data-stream`, in the namespace `lakehouse`. Decisions: ADR 0012, ADR 0013.

```
otel.spans ───────────────────────────────► red_metrics ───► lake.gold.stream_service_minute
otel.logs ────────────────────────────────► log_templates ─► lake.gold.stream_template_minute
otel.spans, otel.metrics, change.events ──► change_cep ────► lake.gold.stream_change
```
All three also write to the topic `features.service_window`, each with its own features, and send what they cannot use to a `*.dlq` topic.

No agent talks to Flink. They will read the results: with SQL from the table (Phase 4) and as features of a model (Phase 3).

## Use
```bash
make up PROFILE=data-stream      # builds the image if it is missing
make build SVC=flink             # after a change of the code; then see "Change a job"
make reconcile DAY=2026-12-28    # compare all three with Spark
kubectl -n lakehouse port-forward svc/flink-rest 8081:8081     # Flink's UI: http://localhost:8081
kubectl -n lakehouse get flinkdeployment,flinksessionjob
kubectl -n lakehouse delete pod -l app=flink                   # the jobs go on from their checkpoint
uv run pytest -m integration tests/integration/test_flink.py   # 8 minutes, kills the TaskManager
```

## `red_metrics`
Rate, errors and duration per service and minute, from the spans of kind `SERVER`. `EventStream` of `flagd` counts in no job: this call stays open for ten minutes or more to listen for changes and ends with an error, so it says nothing about the requests. Spark leaves it out too (`services/common/requests.py`).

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

## `log_templates`
How often a service wrote each kind of message in a minute, and which kinds it had never written before. All messages that differ only in numbers, ids and the like have the same `template_id` (`services/common/templates.py`), the same one as in Spark and in the tool `search_logs`.

- **Reported once.** The job keeps the templates of each service in its state, so after a crash none is new again. A job without state reads from the oldest message in Kafka on. A template from before that, which Kafka has forgotten, is then new once more.
- **Nothing is new on the first day.** For 24 hours after the first log of a service `new_templates` is NULL, since everything would be new.

```sql
SELECT service, first_at, message FROM lake.gold.stream_template_minute
WHERE day = DATE '2026-12-29' AND first_at IS NOT NULL;
```

## `change_cep`
Finds a deploy, config or scale of a service that is followed by trouble at the same service within 10 minutes. It raises no alert. A change shortly before trouble makes a service a stronger suspect, and that is what the model of Phase 3 gets to know.

1. SQL counts per service and minute: requests, failed requests, pods that should be there and that are ready, changes.
2. `Watch` decides when trouble begins, by the definition of `in_trouble` in `docs/features.md`: too many requests fail, or a pod is not ready for the second minute. Pods count because in S05 no request fails.
3. `MATCH_RECOGNIZE` looks for `(C T)`: a change, then the beginning of trouble. Another change in between starts anew.

Each change gives a row at once. If trouble follows, a second row has `trouble_at`, and the message with `revision` 1 says `trouble_after_change: true`. What the job does not blame on a change: trouble that had already begun before it, and flags, which name no service.

```sql
SELECT service, changed_at, detail, max(trouble_at) trouble_at FROM lake.gold.stream_change
WHERE day = DATE '2026-12-30' GROUP BY 1, 2, 3;
```

**What counts, and when, in both jobs.** A record counts in the minute in which it was known: it had arrived in Kafka and was over. What came more than 2 minutes after its end counts nowhere. That is the rule of `feat_service_window`. A minute is counted once, when time has gone past it, so it has no second row.

**Why a change can take a minute.** Flink's time goes on only when all topics have sent something newer. `change.events` is silent most of the time, and after 1 minute Flink stops waiting for it. In S05 the row of the change came 69 s after the change, and the match 8 s after the trouble began.

## After a crash
Every 60 seconds Flink saves a checkpoint in the bucket `flink`: how far it read in Kafka, and the spans of all open minutes.

| What dies | What happens |
|---|---|
| TaskManager | Kubernetes makes a new pod, and the jobs start from the last checkpoint. They read the messages since then again |
| JobManager | The same. It finds the jobs and the checkpoint through a ConfigMap (`high-availability`) |
| The whole cluster (`make down`) | Checkpoints are forgotten. The next one starts with the oldest message in Kafka and writes those minutes again; the rule above picks the complete row |

- **Table: exactly once.** Rows are written with the checkpoint that contains them, so they are visible up to a minute later.
- **Topic: at least once, at once.** A message can come twice. The newest one of a minute counts.

- **Timers can get lost, minutes cannot.** PyFlink 2.3.1 hands new timers to Flink only when time goes on, not before a checkpoint. A timer set just before a checkpoint is then missing in it, and gone after a crash. So the job keeps its open minutes per service, and each timer tells all of them that are due (`Minutes` in `red.py`). Only a service that never sends anything again could miss its last minute.

## Change a job
A running job keeps the code it was started with, also after a restart of its pods: Flink stores the job as it was submitted.

1. `make build SVC=flink`, with a new version of the image in `cluster.yaml` and `flink-operator.yaml`. Commit, push, `make up`. All jobs go on, still with their old code.
2. **Then, in a second commit,** raise `restartNonce` in the `spec` of the job in `jobs.yaml`. The operator then stops it with a savepoint and starts the new code from there. With both in one commit the JobManager goes away while it stops the job; the job is then lost and hangs in `RECONCILING` with `Job Not Found`. Point 3 helps.
3. If the state itself or the SQL of a job has changed, the savepoint may not fit. Then `kubectl -n lakehouse delete flinksessionjob <name>`: ArgoCD creates it again, and it reads everything in Kafka once more. Rows come twice, with the same values; for `red_metrics` the rule above picks one.
4. If `red_metrics` now counts less than before, the rule above would pick the old rows. Then delete those that are larger than the new ones. Rows from before the oldest message in Kafka exist only once, so keep them.

## Flink next to Spark
`make reconcile DAY=...` compares both for a whole day. It writes `lake.gold.red_reconciliation` for `red_metrics` and `lake.gold.feature_reconciliation` for the other two. It ends with an error if requests, errors or p99 are off by 2% or more, or if anything differs for no known reason.

- **A day of the shop:** loads the newest messages into silver, then compares the minutes that both sides know.
- **A generated day** exists only as files. So a job sends its messages through topics `replay.*`, with the time at which they arrived, and all three jobs run a second time to read them, one after the other. This takes 7 minutes. Jobs, topics and tables are removed afterwards.
- **Off** is the sum of the differences of all minutes, each without its sign, as a share of Spark's sum. So too much in one minute does not hide too little in another.

**`red_metrics`:** the one known reason is `late`: Spark reads a whole day, also spans that came after Flink had closed the minute. To prove it, Spark counts twice, once with all spans and once with those that came in time by Kafka's clock. If Flink has the second result, the late spans are the whole difference. If not, the minute is `unexplained`.

**`log_templates` and `change_cep`** have to be equal: for each service, minute and template how often it was written and whether that was the first time; for each change whether trouble followed, and in which minute. Spark's side comes from `silver.stg_logs` and from `feat_service_window`, with the rule of 2 minutes. So there is no late data that only one of them has, and each difference is `unexplained`.

```sql
SELECT * FROM lake.gold.red_reconciliation WHERE source = 'shop' AND day = DATE '2026-12-28' AND reason IS NOT NULL;
```

## Files
| File | |
|---|---|
| `streaming/flink/red_metrics/red.py` | The rules, plain Python: which spans count, percentiles. `tests/test_red_metrics.py` tests it without Flink |
| `streaming/flink/red_metrics/job.py` | The job around it: tables, state, timers |
| `streaming/flink/log_templates/templates.py`, `job.py` | The message and its template; the job around it |
| `streaming/flink/change_cep/trouble.py`, `job.py` | What a message says about a service, and when trouble begins; the job with the pattern |
| `streaming/flink/read.py` | How the two jobs above read topics: check, parse, dead letters |
| `streaming/flink/otlp.py` | OTLP as JSON: attributes, texts, and when a record was known |
| `streaming/flink/connect.py` | How jobs reach Kafka and the lakehouse |
| `streaming/flink/replay.py` | Sends the messages of a generated day through Kafka |
| `streaming/flink/submit.py` | Starts and removes an extra job from this machine |
| `lakehouse/reconcile.py`, `lakehouse/spark/reconcile.py`, `reconcile_features.py` | `make reconcile`: replay and report; the comparisons themselves |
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
In Prometheus, every 30 seconds. All carry `job_name`. The last two appear only once they have counted something, so a missing one means 0.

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
| Pods | JobManager 1 GiB, one TaskManager 2.25 GiB with 4 slots, operator 448 MiB | One cluster per job, more TaskManagers |
| Checkpoints | SeaweedFS | S3 |
| Parallelism | 1 | Up to the partitions of the topic |

## Limitations
- **Flink cannot take two Python jobs at once.** One of them is refused, and the retries can fill up the JobManager until it is killed. So the operator works on one thing at a time (`reconcile.parallelism: 1`) and waits up to 2 minutes for an answer. A job that you start by hand while the operator starts one can still be refused; try again.
- The operator reads its configuration only when it starts: after a change, `kubectl -n flink-operator rollout restart deploy`.
- **Memory is tight.** Each job has a Python process of 150 to 200 MB in the TaskManager, next to Java. Flink does not limit it. The three jobs and one more for a replay or a test fit, a fifth does not. `cluster.yaml` divides the memory between Java and Python; after a change there, let `change_cep` read everything once and look at the memory.
- If one job runs out of memory, all restart, since they share the TaskManager.
