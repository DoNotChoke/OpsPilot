# Lakehouse

Tables that keep the telemetry for good. Kafka forgets after a day or two; what Spark and Flink write here stays, and Trino answers SQL on it. Part of the data profiles, in the namespace `lakehouse`.

```
Trino, Spark (later Flink) ── which files belong to the table? ──► Lakekeeper ──► Postgres
        │                                                              │
        └──────────── read and write the files (Parquet) ──────► SeaweedFS ◄┘ table metadata
```

| Part | Job | Files |
|---|---|---|
| SeaweedFS | Stores files, spoken to like Amazon S3. Bucket `lake` | `infra/values/seaweedfs.yaml` |
| Iceberg | No server but a format: a list of files makes a table, with changes and older versions | |
| Lakekeeper | The catalog: knows each table's current version, so that two writers do not overwrite each other | `infra/values/lakekeeper.yaml` |
| Postgres | Memory of Lakekeeper, later also of Airflow and ITSM. Not the one of profile `agent` | `infra/k8s/postgres/base`, `infra/k8s/lakehouse` |
| Trino | SQL on the tables. One node | `infra/values/trino.yaml` |
| Job `lakehouse-setup` | After every sync: initialises Lakekeeper, creates its warehouse `lake` or renews its S3 key | `infra/k8s/lakehouse/setup.py` |

## Use
```bash
make up PROFILE=data
kubectl -n lakehouse exec -it deploy/trino-coordinator -- trino --catalog lake
uv run pytest -m integration tests/integration/test_lakehouse.py    # about a minute
```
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
| `s3-lakekeeper`, `s3-trino`, `s3-spark` | One S3 key each. No client may create a bucket or use another one |
| `postgres-roles` | Passwords of Postgres, one role and database per component |
| `lakekeeper-encryption` | Lakekeeper encrypts the S3 key in its database with it. If it is lost, so is the catalog |

- **Lakekeeper hands out no access to files.** It can sign S3 requests for clients, but with SeaweedFS a client could change a request after it was signed (Lakekeeper's documentation, "Storage"). So this is off, and every client brings its own key.
- **SeaweedFS asks for a key only on its S3 port 8333.** Master, volume and filer would show every file, so a NetworkPolicy closes them.
- **Lakekeeper and Trino have no login.** Only pods in `lakehouse` reach them. T40 adds the Trino user for agents.
- The chart of SeaweedFS asks for a ClusterRole that can create and delete pods anywhere. It is off.

## Local and EKS
| | Local | EKS |
|---|---|---|
| Files | SeaweedFS, one pod, 20 GiB volume | Amazon S3: another endpoint and other keys |
| Trino | One node, 1 GiB heap, 400 MB per query | Coordinator and workers |
| Postgres | One pod | RDS |

## Limitations
- After a change of `S3_CLIENTS` SeaweedFS must be restarted: `kubectl -n lakehouse rollout restart deploy/seaweedfs-all-in-one`.
- A query that needs more than 400 MB fails. That is enough for the `small` data, not for big joins.
- Through `kubectl port-forward` every new connection to Trino costs a second. Reuse one, as the tests do.
