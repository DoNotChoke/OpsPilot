# Evidence P2-04 SeaweedFS + Iceberg + Trino

2026-12-27 and 2026-12-28, `kind-opspilot`, profile `data`.

## One table, two engines (T39)
`tests/integration/test_lakehouse.py`, 5 passed in 75 s:
- **Trino** creates a table, inserts two rows and updates one. `FOR VERSION AS OF` still gives the row as it was before.
- **Spark 4.1.4** with Iceberg 1.12.0 reads that table, inserts a row and updates another. Trino then sees all three rows.
- **Keys:** the keys of Lakekeeper, Trino and Spark differ, list the bucket `lake` and get 403 when they try to create another. Without a key the answer is 403.
- **Network:** a pod of another namespace reaches port 8333 of SeaweedFS, but not its filer, master or volume port, nor Lakekeeper. Of Trino it reaches only 8443, which asks for a password.
- **Restart:** all four pods deleted at once are ready again after 15 s, and the table has the same rows.

## Off and on again
```
$ make down PROFILE=data        # 42 s
persistentvolumeclaim/data-postgres-0             Bound
persistentvolumeclaim/seaweedfs-all-in-one-data   Bound
$ make up PROFILE=data          # 67 s
SELECT * FROM lake.probe.keep   -> 7, written before
```
The setup job found the warehouse and renewed its key. Its first try failed because SeaweedFS was still starting; it repeats by itself.

## The truth, and who cannot read it (T40)
```
$ make truth-sync
92 finished records, 92 of them new in truth.shop.fault_injections
$ make truth-sync
92 finished records, 0 of them new in truth.shop.fault_injections
```
`tests/integration/test_truth.py`, 27 passed in 5 s. As the user `agents`:
- **May:** `SELECT` on a table in `lake.bronze`.
- **Refused with "Access Denied", 19 statements:** reading the truth directly, through `$files`, `EXPLAIN`, `DESCRIBE`, `SHOW STATS`, `SHOW CREATE TABLE`, `EXECUTE IMMEDIATE`, `table_changes` and a view; listing its schemas; the queries and catalogs in `system`; a schema of `lake` that is not listed; `INSERT`, `DROP`, `CREATE SCHEMA` and `GRANT`; and registering the files of the truth as a table of its own.
- **Cannot become `admin`:** neither with the header `X-Trino-User`, nor with `X-Trino-Original-User`, nor with `SET SESSION AUTHORIZATION`.
- **Sees no query of others:** `/v1/query/<id>` of the admin answers 403.

Without a password or with a wrong one Trino answers 401, and plain HTTP is refused. In S3 the bucket `truth` answers 403 to no key, `trino` and `spark`, and 200 only to `lakekeeper` and `trino-truth`; the last one gets 403 on `lake`.

`make eval` was not run again: neither `evals/` nor `target/injector.py` changed, and both know only the local file.

## Memory
Highest working set in 30 minutes with these tests, in MiB:

| Pod | Used | Requested | Limit |
|---|---|---|---|
| Trino | 1205 | 1536 | 2048 |
| SeaweedFS | 206 | 384 | 768 |
| Postgres | 125 | 256 | 512 |
| Lakekeeper | 49 | 128 | 256 |

The tables here have a few rows. T44 measures again with real data. Profile `data` requests 8.10 of 12 GiB; the whole VM uses 7.8 of 15.7 GiB.
