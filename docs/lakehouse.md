# Lakehouse

Tables that keep the telemetry for good. Kafka forgets after a day or two; what Spark and Flink write here stays, and Trino answers SQL on it. Part of the data profiles, in the namespace `lakehouse`.

```
Trino, Spark (later Flink) ── which files belong to the table? ──► Lakekeeper ──► Postgres
        │                                                              │
        └──────────── read and write the files (Parquet) ──────► SeaweedFS ◄┘ table metadata
```

| Part | Job | Files |
|---|---|---|
| SeaweedFS | Stores files, spoken to like Amazon S3. Buckets `lake`, `truth` and `landing` (files of the generator, `docs/generator.md`) | `infra/values/seaweedfs.yaml` |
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
Settings for Spark are in `tests/integration/spark.yaml`. T43 moves them into an image.

`make down PROFILE=data` keeps the tables: the volumes of SeaweedFS and Postgres and the Secrets stay, and the next `make up` finds them. To start from nothing, delete the namespace `lakehouse`.

## Keys
`make up` creates them once and keeps them. None is in git.

| Secret | For |
|---|---|
| `s3-identities` | SeaweedFS: all clients and their buckets (`S3_CLIENTS` in `scripts/gitops.py`) |
| `s3-lakekeeper`, `s3-trino`, `s3-trino-truth`, `s3-spark`, `s3-generator` | One S3 key each. No client may create a bucket or use another one |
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

## Local and EKS
| | Local | EKS |
|---|---|---|
| Files | SeaweedFS, one pod, 20 GiB volume | Amazon S3: another endpoint and other keys |
| Trino | One node, 1 GiB heap, 400 MB per query | Coordinator and workers |
| Trino's certificate | Signed by itself, made by `make up` | From cert-manager |
| Postgres | One pod | RDS |

## Limitations
- SeaweedFS reads its clients only when it starts, so `make up` restarts it after a change of `S3_CLIENTS`.
- A new bucket must be named twice in `infra/values/seaweedfs.yaml`, in `createBuckets` and in the annotation, or ArgoCD does not run the job that makes it.
- The error of Trino differs for a table that does not exist and one that is forbidden. So `agents` could find out by guessing that a table or column of the truth exists, but not what is in it.
- A query that needs more than 400 MB fails. That is enough for the `small` data, not for big joins.
- Through `kubectl port-forward` every new connection to Trino costs a second. Reuse one, as the tests do.
