# Evidence P2-05 Spark: bronze → silver

2026-12-28, `kind-opspilot`, profile `data`, generated history of P2-03.

## Spans from landing to gold (T43)
```
$ make spark JOB="raw_spans stg_spans fact_service_minute" DAY=2026-09-21 DAYS=3
{"job": "raw_spans", "day": "2026-09-21", "messages": 90883, "seconds": 6.4}
{"job": "raw_spans", "day": "2026-09-22", "messages": 91081, "seconds": 3.6}
{"job": "raw_spans", "day": "2026-09-23", "messages": 90909, "seconds": 3.5}
{"job": "stg_spans", "day": "2026-09-21", "spans": 780077, "duplicates_removed": 7804, "seconds": 13.2}
{"job": "stg_spans", "day": "2026-09-22", "spans": 772838, "duplicates_removed": 7760, "seconds": 12.4}
{"job": "stg_spans", "day": "2026-09-23", "spans": 779898, "duplicates_removed": 7720, "seconds": 12.5}
{"job": "fact_service_minute", "day": "2026-09-21", "rows": 16122, "requests": 317879, "seconds": 1.3}
{"job": "fact_service_minute", "day": "2026-09-22", "rows": 16039, "requests": 315643, "seconds": 0.5}
{"job": "fact_service_minute", "day": "2026-09-23", "rows": 16204, "requests": 317820, "seconds": 0.5}
```
The pod used up to 2.45 GB (without the page cache) of its 3 GiB. With 2.5 GiB it was killed in `stg_spans`.

### Compared with the generator
For the spans that the generator made on 22 September, counted in Trino, against its report in `defects/`:

| | Generator | Silver |
|---|---|---|
| Spans | 772,838 | 772,838, all with a different `(trace_id, span_id)` |
| Duplicates | 7,760 injected | 7,760 removed |

`tests/integration/test_spark_on_cluster.py` checks this, runs the three jobs again and compares the number of rows and a checksum of silver and gold for all three days: no difference. 1 passed in 127 s.

### Rate, errors and duration in Trino
```sql
SELECT service, sum(requests), 100.0 * sum(errors) / sum(requests), sum(requests) / 1440.0,
       approx_percentile(p95_ms, 0.5)
FROM lake.gold.fact_service_minute WHERE day = DATE '2026-09-22' GROUP BY 1 ORDER BY 2 DESC
```
```
service             requests  errors %  per minute  median of p95_ms
flagd                 117683      0.01       81.72               0.2
frontend               74643      0.08       51.84              28.2
product-catalog        40427      0.01       28.07              12.2
frontend-proxy         38946      0.09       27.05              27.1
cart                   19390      0.01       13.47               1.8
currency                5721      0.00        3.97               0.0
shipping                4109      0.46        2.85               1.3
recommendation          3260      0.06        2.26               6.5
ad                      3249      0.03        2.26               1.6
checkout                2064      0.92        1.43              33.6
quote                   2064      0.92        1.43               0.2
payment                 2045      0.00        1.42               0.4
email                   2042      0.00        1.42               2.5
```
`load-generator` is missing because nobody calls it.

### Tests and image
- `tests/spark`, 12 passed in 20 s with a local Spark, no cluster needed. One of them counts a generated hour in plain Python and finds the same requests and p95 in gold for every service and minute.
- `make build SVC=spark` builds arm64 and amd64; the amd64 image starts under emulation and reports Spark 4.1.4 with Java 21.
- The key of Spark gets 200 for reading `landing`, 403 for writing to it and 403 for `truth`.

## All signals, from files and from Kafka (T44)
### The shop, from Kafka
```
$ make spark JOB=raw_shop DAY=2026-12-28
{"job": "raw_shop", "missing": 0, "otel.spans": 1417283, "otel.logs": 208433, "otel.metrics": 186695, "k8s.events": 68, "change.events": 15, "seconds": 28.6}
$ make spark JOB="raw_shop raw_shop silver" DAY=2026-12-28
{"job": "raw_shop", "missing": 0, "otel.spans": 15002, "otel.logs": 2211, "otel.metrics": 2025, "k8s.events": 0, "change.events": 0, "seconds": 8.5}
{"job": "raw_shop", "missing": 0, "otel.spans": 196, "otel.logs": 26, "otel.metrics": 81, "k8s.events": 0, "change.events": 0, "seconds": 3.6}
{"job": "stg_spans", "rows": 2497867, "duplicates_removed": 0, "dead_letters": 0, "seconds": 99.6}
{"job": "stg_logs", "rows": 670833, "duplicates_removed": 0, "dead_letters": 0, "seconds": 23.4}
{"job": "stg_metrics", "rows": 1019407, "duplicates_removed": 0, "dead_letters": 0, "seconds": 7.8}
{"job": "stg_k8s_events", "rows": 68, "duplicates_removed": 0, "dead_letters": 0, "seconds": 0.7}
{"job": "stg_changes", "rows": 0, "duplicates_removed": 0, "dead_letters": 1, "seconds": 0.6}
```
A second run only adds what came in the meantime. The day so far has 2,497,867 spans in the text of bronze, and as many in silver. The dead letter is the one that the test sent.

One real hour, 09:00 to 10:00 UTC, logs in Loki (`count_over_time`) and in `stg_logs`:

| Service | Loki | Silver | | Service | Loki | Silver |
|---|---|---|---|---|---|---|
| `ad` | 1382 | 1382 | | `load-generator` | 12472 | 12472 |
| `cart` | 8232 | 8232 | | `payment` | 3380 | 3380 |
| `checkout` | 3380 | 3380 | | `product-catalog` | 18636 | 18636 |
| `currency` | 2431 | 2431 | | `quote` | 845 | 845 |
| `email` | 845 | 845 | | `recommendation` | 1391 | 1391 |
| `frontend` | 15488 | 15488 | | `shipping` | 2623 | 2623 |
| `frontend-proxy` | 16489 | 16489 | | | | |

### Seven generated days
2 to 8 November; from the 5th on, logs are JSON. Compared with the report in `defects/`:

| | Generator | Silver |
|---|---|---|
| Spans | 5,013,452 | 5,013,452 |
| Duplicates | 50,227 | 50,227 removed |
| Logs without the access log | 1,099,085, of them 585,772 in JSON | 1,099,085, none with JSON left in `message` |
| Dead letters | | 0 |

### The same through Kafka and through files
5 November, 14:00 to 15:00, once from the bucket and once through topics made for the test. Rows that only one side has:
```
otel.spans     48629 rows   0 only in the file   0 only in Kafka
otel.logs      13364        0                    0
otel.metrics    7200        0                    0
k8s.events        23        0                    0
change.events      2        0                    0
```

### A message that breaks its contract
```
topic          reason                                     origin                                                offset
change.events  data must not contain {'by'} properties    kafka/_cVtNhtGSpy6j7rFSNURXw/change.events/0          15
```

### Checking takes time
`stg_spans` for one generated day took 13 s without a check of the contract, 57 s with it, and 24 s now. Spark had moved the check into two places of its plan, and the dead letters made it run a third time. Now each message is checked once, and again only if there is a broken one. The pod uses up to 2.49 GB of its 3 GiB.

### Tests
- `tests/spark`, 42 passed in 46 s: the same rows from a file and from the format of Kafka, old and new logs, levels, a new optional field, new columns in an old table, broken messages, gaps in offsets. The fast validator agrees with `jsonschema` on every example with each of its parts taken away.
- `tests/integration/test_spark_on_cluster.py`, 3 passed in about 5 minutes. The template ids that `opsdata-mcp` finds in Loki are the ones in `stg_logs`.

## T45: owners of services, and a very active user
### History
`make spark JOB=dim_service DAY=2026-11-02` finds 18 services with 21 versions. Every minute of `gold.fact_service_minute`, generated or real, has exactly one owner. `currency` changes its team on 4 November at 10:00:

| Owner on that day | First minute with a request | Last | Minutes |
|---|---|---|---|
| `team-payments` | 00:01 | 09:59 | 384 |
| `team-checkout` | 10:02 | 23:59 | 674 |

2 to 8 November per team, answered by Trino in 0.2 s:

| Team | Requests | Errors |
|---|---|---|
| `team-platform` | 756,858 | 0.005% |
| `team-web` | 733,518 | 0.377% |
| `team-catalog` | 303,253 | 0.023% |
| `team-checkout` | 221,150 | 0.133% |
| `team-payments` | 27,427 | 0.113% |

### Skew
```
$ uv run python -m scripts.skew 2026-11-02 2026-11-02 docs/evidence/P2-05
| Way | Requests | Seconds | Tasks | Largest | Median | Longest task | All tasks |
|---|---|---|---|---|---|---|---|
| broadcast | 97735 | 3.79 (3.76 to 4.46) | | | | | |
| before | 97735 | 6.86 (6.34 to 7.12) | 4 | 77674 | 39809 | 6.8 s | 7.8 s |
| split | 97735 | 2.48 (2.44 to 2.84) | 10 | 40244 | 27250 | 2.0 s | 9.0 s |
| minute | 97735 | 0.29 (0.23 to 0.49) | 6 | 73775 | 37050 | 0.2 s | 0.8 s |
```
Seconds: median of three runs, with the fastest and the slowest. Partitions are counted in rows of both sides. The event logs of Spark are next to this file (`skew-before`, `skew-split`, `skew-minute`, as `.jsonl.gz`), one event per line. What it means is in `docs/lakehouse.md`.

A first try with two days ran the same plan twice under two names, both with broadcast, and took 18.7 and 14.2 s. So differences below about a third say nothing here.

### Tests
- `tests/spark/test_dim_service.py`: for random changes every moment has the owner of the last change; any order and repeats give the same history; a late change splits a version; the file covers all services of the generator.
- `tests/spark/test_skew.py`: both ways to join count the same as plain Python, also across minutes.
