# Evidence P2-04 SeaweedFS + Iceberg + Trino

2026-12-27, `kind-opspilot`, profile `data`. T40 (truth bucket) follows.

## One table, two engines (T39)
`tests/integration/test_lakehouse.py`, 5 passed in 75 s:
- **Trino** creates a table, inserts two rows and updates one. `FOR VERSION AS OF` still gives the row as it was before.
- **Spark 4.1.4** with Iceberg 1.12.0 reads that table, inserts a row and updates another. Trino then sees all three rows.
- **Keys:** the keys of Lakekeeper, Trino and Spark differ, list the bucket `lake` and get 403 when they try to create another. Without a key the answer is 403.
- **Network:** a pod of another namespace reaches port 8333 of SeaweedFS, but not its filer, master or volume port, nor Lakekeeper or Trino.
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

## Memory
Highest working set in 30 minutes with these tests, in MiB:

| Pod | Used | Requested | Limit |
|---|---|---|---|
| Trino | 1039 | 1536 | 2048 |
| SeaweedFS | 139 | 384 | 768 |
| Postgres | 107 | 256 | 512 |
| Lakekeeper | 48 | 128 | 256 |

The tables here have a few rows. T44 measures again with real data. Profile `data` requests 8.10 of 12 GiB; the whole VM uses 7.8 of 15.7 GiB.
