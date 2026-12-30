# Lakehouse

Tables that keep the telemetry for good. Kafka forgets after a day or two; what Spark and Flink write here stays, and Trino answers SQL on it. Part of the data profiles, in the namespace `lakehouse`.

```
Trino, Spark, Flink ───────── which files belong to the table? ──► Lakekeeper ──► Postgres
        │                                                              │
        └──────────── read and write the files (Parquet) ──────► SeaweedFS ◄┘ table metadata
```

| Part | Job | Files |
|---|---|---|
| SeaweedFS | Stores files, spoken to like Amazon S3. Buckets `lake`, `truth`, `landing` (files of the generator, `docs/generator.md`) and `flink` (its checkpoints) | `infra/values/seaweedfs.yaml` |
| Iceberg | No server but a format: a list of files makes a table, with changes and older versions | |
| Lakekeeper | The catalog: knows each table's current version, so that two writers do not overwrite each other | `infra/values/lakekeeper.yaml` |
| Postgres | Memory of Lakekeeper, later also of Airflow and ITSM. Not the one of profile `agent` | `infra/k8s/postgres/base`, `infra/k8s/lakehouse` |
| Trino | SQL on the tables, with a catalog per warehouse. One node | `infra/values/trino.yaml` |
| Job `lakehouse-setup` | After every sync: initialises Lakekeeper, creates its warehouses `lake` and `truth` or renews their S3 key | `infra/k8s/lakehouse/setup.py` |

## Use
```bash
make up PROFILE=data
make truth-sync        # copy finished truth records to truth.shop.fault_injections
uv run pytest -m integration tests/integration/test_lakehouse.py tests/integration/test_truth.py    # 80 s
```
SQL by hand, as `admin`:
```bash
kubectl -n lakehouse get secret trino-users -o go-template='{{.data.admin | base64decode}}{{"\n"}}'
kubectl -n lakehouse exec -it deploy/trino-coordinator -- trino --server https://localhost:8443 \
  --truststore-path /etc/trino/server/ca.crt --user admin --password --catalog lake
```
In Python: `with connect() as sql: sql("SELECT ...")` from `lakehouse/trino.py`.
```sql
CREATE SCHEMA lake.probe;
CREATE TABLE lake.probe.t (id bigint, name varchar);
SELECT snapshot_id, committed_at, operation FROM lake.probe."t$snapshots";
SELECT * FROM lake.probe.t FOR VERSION AS OF <snapshot_id>;
```
## Spark jobs
```bash
make spark JOB=raw_shop DAY=2026-12-28                          # everything new in Kafka
make spark JOB="bronze silver gold" DAY=2026-11-02 DAYS=7       # generated days: about 45 s each
make spark JOB=features DAY=2026-11-02 DAYS=7                   # needs the day before in silver
make labels                                                     # the answers for training, next to the truth
make spark JOB="stg_logs" DAY=2026-12-28                        # one table
make build SVC=spark    # after a change of the code; `make spark` only builds an image that is missing
```
A job fills one table for one day, and is named after it. `bronze`, `silver`, `gold` and `features` stand for all jobs of a layer. Features and labels have their own page: `docs/features.md`.

```
Kafka (the shop) ────raw_shop───┐
                                ├──► bronze.raw_* ──stg_*──► silver.stg_* ──► gold.fact_service_minute
landing (generator) ──raw_*─────┘    one row per            │ one row per span,       per service
                                     message                │ log, value, event       and minute
                                                            └► bronze.dead_letters
services.jsonl ─────────────────────dim_service──────────────► silver.dim_service

silver.stg_spans ──► silver.stg_calls ──┬──────────────► gold.service_dependency_edge ─┐
silver.stg_metrics ─────────────────────┴─► gold.fact_alert ──► gold.fact_incident ◄───┘
alert-bridge ──alert-sync──► bronze.raw_alerts ──┘
silver.stg_changes ──► gold.fact_deployment

silver.stg_{spans,logs,metrics,changes} ──► features.feat_service_window ─┐
gold.fact_incident + fact_alert, silver.stg_calls ────────────────────────┴─► features.feat_incident_candidate
```

| Topic | Bronze | Silver | One row per |
|---|---|---|---|
| `otel.spans` | `raw_spans` | `stg_spans` | Span; the same `trace_id` and `span_id` only once |
| `otel.logs` | `raw_logs` | `stg_logs` | Log record, with `level`, `message` and `template_id` |
| `otel.metrics` | `raw_metrics` | `stg_metrics` | Value of a gauge or sum. Times in s, sizes in By, shares in 1 |
| `k8s.events` | `raw_k8s_events` | `stg_k8s_events` | State of a Kubernetes event |
| `change.events` | `raw_changes` | `stg_changes` | Change |

`silver.stg_calls` has one row per call between two services, from the span of the caller. So it also has calls that never arrived; the name of the other side then comes from the attributes. `known_at` and `known_failed` say from when a call could be used and what was known about it then.

`silver.log_templates` has the first time that a service wrote each template. It is made from all days at once.

| Gold | One row per |
|---|---|
| `fact_service_minute` | Service and minute: rate, errors and duration (RED) from the spans of kind `server`, as the service saw them. Without `EventStream` of `flagd`, which stays open for minutes |
| `red_reconciliation` | Service and minute: the same from Flink and from Spark, and why they differ (`make reconcile`, `docs/streaming.md`) |
| `stream_service_minute`, `stream_template_minute`, `stream_change` | Written by Flink while the data arrives (`docs/streaming.md`) |
| `feature_reconciliation` | Template in a minute, or change: what Flink and what Spark say about it (`make reconcile`) |
| `service_dependency_edge` | Caller, called service and minute: the same as the caller saw it |
| `fact_deployment` | Change that starts new pods: `deploy`, `config` or `scale`, with the old and new image tag. Flags are only in `stg_changes` |
| `fact_alert` | Alert with start and end |
| `fact_incident` | Incident with its alerts and services |

`lakehouse/queries/` has a sample query for each table of Spark except the two reconciliations, named after the table, and also for the two of `features`. All answer in under a second.

### Rules for all jobs
- **A job can always run again.** It replaces the day in its table in one step. Readers see the old day or the new one, never half of each. `raw_shop` adds instead, from the last offset in the table (ADR 0011).
- **Bronze keeps messages as they came**, with `source` (`shop` or `generator`), `origin` (file or partition) and `arrived`. So silver can always be made again. The day of bronze is that of arrival, the day of silver that of the record itself.
- **Silver needs the day after its own in bronze**, since late records arrive up to two hours later. With several days, `make spark` therefore finishes a job for all days before it starts the next one. The last day lacks its latest records until the following one is loaded.
- **`arrived` is exact, also for files.** The lines of a generated file are in the order in which they arrive. So a line came when the newest span before it began. For spans in the file of the next hour only that hour is known, and its end is taken.
- **One parser for real and generated messages.** So a model cannot learn the difference.
- **Each thing is there once**, the copy that came first. `copies` says how many there were. Logs, metrics and changes have no id, so there only whole messages that came twice are removed; two equal lines in one message are two.
- **A message that breaks its contract does not stop a job.** It goes to `bronze.dead_letters` with the reason and is counted in the report. The check uses the files in `contracts/`, so after a change of a contract just run silver again.
- **What the shop adds is no problem, what we change is.** OTLP may get new fields, and the jobs ignore them. `change.events` is our own format and allows no unknown field; change the contract first.
- A table gets new columns when its job wants them (`ensure`). Old rows have NULL there.

### Alerts and incidents
`fact_alert` has two sources, told apart by `source`:

| | `shop` | `generator` |
|---|---|---|
| Found by | Prometheus, with `observability/rules/shop.yaml` | The job `fact_alert`, since these days never went through Prometheus |
| Comes by | `make alert-sync`, once with profile `agent` and once with `data`. In between, the alerts are in `data/alerts/alerts.jsonl` | `make spark` |
| `known_at` | When alert-bridge got the message | Same as `starts_at`. Calls count from the minute in which they were known, without those that came over two minutes late |

The job has the same seven alerts with the same thresholds (a test compares them), but it cannot be equal, because generated days have a tenth of the requests and one metric per minute:
- It looks at five minutes together instead of two, and two calls have to fail or be slow. One bad call of eight would already be 13%.
- "Requests are missing" counts traces and not calls, and only for services with 30 traces in five minutes. The calls of one trace come together, so their number jumps by chance. For quiet services like `payment` this alert therefore never comes.
- A condition has to hold in two minutes in a row.
- Only `ad` and `recommendation` have a CPU limit, as in the shop.

**The job does not know the truth.** Of the 270 faults of 90 days it finds 224, with one incident without a fault. The others cannot be seen by these rules: no alert looks at a growing queue (`kafka_lag`), and services without a CPU limit that get 2 to 3 times slower still answer in milliseconds (`cpu_saturation`).

`fact_incident` files the alerts in the order in which they got known, with the function of `alert-bridge` (`services/alert_bridge/grouping.py`). For the 169 alerts of the evals this gives the same 33 incidents. A fault can have several incidents, if its alerts pause or after half an hour. `first_service` had the first alert (of several in the same minute, the first in the alphabet). Often that is a caller and not the cause.

### Services and their owners
`silver.dim_service` has one row per service and time with the same owner (SCD2). `valid_to` is the first moment after it, NULL if it is still valid. So each moment has exactly one version, from the first change of a service until it is removed.

| service | owner | valid_from | valid_to |
|---|---|---|---|
| `currency` | `team-payments` | 2026-01-05 09:00 | 2026-11-04 10:00 |
| `currency` | `team-checkout` | 2026-11-04 10:00 | NULL |

A fact belongs to the team that owned the service at that time; `lakehouse/queries/fact_service_minute.sql` shows the join.
- **The teams are invented**, since the shop has none. The changes are in `lakehouse/spark/services.jsonl`, one per line: `service`, `owner` and `at`. An `owner` of null means that the service is gone from then on. Three services change their team during the generated 90 days.
- **The job reads all changes and makes the whole table again**, once per run and not per day. So the order in which changes arrive, and how often, makes no difference. A late change splits an older version.
- If two changes of a service have the same time, the owner that comes last in the alphabet wins. The file has no such case. Changes from the ITSM database (T54) have a real order.

### When one key has most of the rows
One user makes 20% of the generated requests. A join by user puts them all into one partition. Measured for "how many requests did the same user make in the minute before", for 97,735 requests of one day:

| Way | Seconds, median of 3 | Tasks | Largest partition | Median partition | Longest task | All tasks |
|---|---|---|---|---|---|---|
| Spark's own choice: one side to every task (broadcast) | 3.8 | | | | | |
| **Before:** by user, as with tables above 10 MB | 6.9 | 4 | 77,674 rows | 39,809 | 6.8 s | 7.8 s |
| AQE splits the partition | 2.5 | 10 | 40,244 | 27,250 | 2.0 s | 9.0 s |
| **After:** by user and minute | 0.3 | 6 | 73,775 | 37,050 | 0.2 s | 0.8 s |

- **With so few rows the problem does not show by itself.** One side is below 10 MB, so Spark copies it to every task and nothing is partitioned by user. For the other ways this was turned off, as if there were more data.
- **Splitting only shares the work, a better key removes it.** Each request was compared with all others of its user on that day. With the minute as a second key it meets only those of two minutes. The largest partition is as large as before, because Spark puts small ones together; the comparisons are what is gone.
- **AQE does not find this by itself.** It looks at compressed bytes, and the same user over and over compresses well: 3 times the rows were only 1.8 times the bytes. Its limits (256 MB, 5 times the median) had to go down to 256 KB and 1.5. The jobs keep Spark's defaults.
- So jobs that join by time windows take the time into the key. The features do not join single requests at all: they count per minute first. Joins with `dim_service` are small enough to be copied to every task.

`uv run python -m scripts.skew 2026-11-02 2026-11-02 docs/evidence/P2-05` repeats it in under a minute.

### Logs
A service can write plain text or JSON; both end up in the same columns. The level comes from the number of OTLP, else from the word, else from the JSON: `trace`, `debug`, `info`, `warn`, `error`, `fatal` or `unknown` (the access log of `frontend-proxy`). `template_id` is the function of `services/common/templates.py`, which `opsdata-mcp` uses too.

### Good to know
- RED is seen by the service that was called. A call that never arrived, as in S03 or S09, is missing here. The view of the caller is in `service_dependency_edge`.
- **Requests in gold compare with the real shop:** those of generated days are divided by `scale` (`GENERATOR_SCALE` in `pod.yaml`, see `docs/generator.md`). In silver they are as they came.
- Histograms of the shop are not in `stg_metrics`: durations come from the spans. They stay in bronze.
- The service of a container metric is the name of its container. `kafka.consumer_group.lag` has none, only the attribute `group`.
- Messages of `make kafka-smoke` are left out of silver.

| File | Job |
|---|---|
| `lakehouse/spark/session.py` | Catalog and S3 settings; `ensure`, `replace` |
| `lakehouse/spark/bronze.py` | Files and Kafka to bronze |
| `lakehouse/spark/contract.py` | Checks messages against their contract with `services/common/contracts.py`, as Flink does |
| `lakehouse/spark/silver.py` | One function per topic, and `stage`, which all share |
| `lakehouse/spark/dim_service.py` | Changes of owner to versions; the changes are in `services.jsonl` |
| `lakehouse/spark/calls.py` | `stg_calls` and `service_dependency_edge` |
| `lakehouse/spark/alerts.py` | `fact_alert` with the rules for generated days, and `fact_incident` |
| `lakehouse/spark/features.py` | `log_templates`, `feat_service_window` and `feat_incident_candidate` |
| `lakehouse/labels.py` | `make labels` |
| `lakehouse/spark/gold.py` | `fact_service_minute` and `fact_deployment` |
| `lakehouse/alert_sync.py` | `make alert-sync` |
| `lakehouse/spark/reconcile.py`, `reconcile_features.py`, `lakehouse/reconcile.py` | Flink next to Spark: the comparisons, and `make reconcile` around it |
| `lakehouse/spark/skew.py`, `scripts/skew.py` | The measurement with the very active user: in the pod, and the start of it with the report |
| `lakehouse/spark/main.py` | What `spark-submit` runs. Prints a line of JSON per job and day |
| `lakehouse/spark/pod.yaml` | The pod: image and version, memory, S3 key |
| `lakehouse/submit.py` | `make spark`: creates the pod, shows its log, removes it, returns its exit code |
| `lakehouse/Dockerfile` | Python 3.12 with Java and Spark from the official image and the libraries, checked by sha256 |

No job knows where Spark runs, so on EKS the same image can work with several pods. A new job is a function `(spark, day) -> counts`, listed in `main.py`; a new topic is an entry in `RAW` and `STAGES`.

Tests in `tests/spark` run on this machine with a lakehouse in a folder. They need Java (`brew install openjdk@21`) and, the first time, Maven for the Iceberg library (48 MB, kept in `~/.cache/opspilot`). `tests/integration/test_spark_on_cluster.py` runs the jobs in the cluster and compares them with the generator, with Kafka and with Loki.

`make down PROFILE=data` keeps the tables: the volumes of SeaweedFS and Postgres and the Secrets stay, and the next `make up` finds them. To start from nothing, delete the namespace `lakehouse`.

## Keys
`make up` creates them once and keeps them. None is in git.

| Secret | For |
|---|---|
| `s3-identities` | SeaweedFS: all clients and their buckets (`S3_CLIENTS` and `S3_READERS` in `scripts/gitops.py`) |
| `s3-lakekeeper`, `s3-trino`, `s3-trino-truth`, `s3-spark`, `s3-generator`, `s3-flink` | One S3 key each. No client may create a bucket or use another one, except that Spark may read `landing` (`S3_READERS`) |
| `trino-users` | Passwords of `admin` and `agents`, and the file with their hashes that Trino reads |
| `trino-server` | Trino's certificate, signed by itself for ten years, and the word its nodes know each other by |
| `postgres-roles` | Passwords of Postgres, one role and database per component |
| `lakekeeper-encryption` | Lakekeeper encrypts the S3 key in its database with it. If it is lost, so is the catalog |

- **Lakekeeper hands out no access to files.** It can sign S3 requests for clients, but with SeaweedFS a client could change a request after it was signed (Lakekeeper's documentation, "Storage"). So this is off, and every client brings its own key.
- **SeaweedFS asks for a key only on its S3 port 8333.** Master, volume and filer would show every file, so a NetworkPolicy closes them.
- **Lakekeeper has no login.** Only pods in `lakehouse` reach it.
- **Trino asks for a password** on port 8443 (HTTPS), the only one open to other pods. It refuses plain HTTP.
- The chart of SeaweedFS asks for a ClusterRole that can create and delete pods anywhere. It is off.

## Truth
What was really broken, for scoring and training. An agent that could read it would only have to copy the answer.

`data/truth/fault_injections.jsonl` stays the source, so `make eval` needs no lakehouse. `make truth-sync` (`target/truth_sync.py`) adds the finished records that the table does not have yet. A record is the same if `injection_id` and `t_start` are. `params` is JSON text, because each fault has other ones.

Between an agent and the truth there are four doors, and each is closed on its own:

| Door | Closed by |
|---|---|
| Trino as `agents` | Rules in `infra/values/trino.yaml`: only SELECT, only in `lake`, only the schemas `bronze`, `silver`, `gold`, `features`. Everything else is refused, also the queries of others, whose text could name a fault |
| Files in S3 | A bucket of its own. Only the keys `lakekeeper` and `trino-truth` open it. Agents have no S3 key, and the one behind their catalog (`trino`) gets 403 |
| Lakekeeper | Reachable only from the namespace `lakehouse` |
| Secrets | No agent or service refers to one of the lakehouse or may read Secrets; a test checks the charts |

A new schema in `lake` is hidden from agents until somebody adds it to the rules. No agent has the password of `agents` yet; Phase 4 hands it out.

No column of gold or of the features comes from the truth: a test watches which tables the jobs read, and Spark has no key for the bucket. Only tests and reports compare the two. The labels for training are in `truth.shop.incident_labels`, behind the same four doors.

## Local and EKS
| | Local | EKS |
|---|---|---|
| Files | SeaweedFS, one pod, 20 GiB volume | Amazon S3: another endpoint and other keys |
| Trino | One node, 1 GiB heap, 400 MB per query | Coordinator and workers |
| Trino's certificate | Signed by itself, made by `make up` | From cert-manager |
| Postgres | One pod | RDS |
| Spark | One pod with 4 threads and 3 GiB | Driver and executors, same image |

## Limitations
- `make down PROFILE=data` deletes what is only in Kafka. Run `raw_shop` before.
- A record that arrives more than two hours before or after its own day is left out of silver, without a message.
- One `make spark` at a time: two pods would need more memory than profile `data` has left (8.1 of 12 GiB are taken, a job needs 3).
- A run leaves the files of the replaced day behind, as part of the older version of the table. Nothing removes them yet (about 100 MB per day and run). Airflow gets a job for it (P2-08).
- With 90 days loaded, SeaweedFS holds 23.5 GB, more than the 20 GiB that its volume asks for. The local volume has no limit, so it goes on until the disk is full.
- SeaweedFS reads its clients only when it starts, so `make up` restarts it after a change of `S3_CLIENTS`.
- A new bucket must be named twice in `infra/values/seaweedfs.yaml`, in `createBuckets` and in the annotation, or ArgoCD does not run the job that makes it.
- The error of Trino differs for a table that does not exist and one that is forbidden. So `agents` could find out by guessing that a table or column of the truth exists, but not what is in it.
- A query that needs more than 400 MB fails. That is enough for the `small` data, not for big joins.
- Through `kubectl port-forward` every new connection to Trino costs a second. Reuse one, as the tests do.
