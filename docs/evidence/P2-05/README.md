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
