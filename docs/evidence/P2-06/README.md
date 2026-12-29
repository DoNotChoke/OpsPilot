# Evidence P2-06 Spark: silver → gold → features

## T46: facts and edges
`make spark JOB="stg_calls gold" DAY=2026-11-02 DAYS=7` takes about a minute for seven generated days: 1,768,969 calls between services, 49 deployments, 163,069 minutes of edges.

### Edges
On each of the seven days there are the same 20 pairs. 18 are in the traces that the generator copies, and two lead to databases, which have no spans of their own:

| Caller | Calls |
|---|---|
| `load-generator` | `frontend-proxy`, `flagd` |
| `frontend-proxy` | `frontend` |
| `frontend` | `ad`, `cart`, `checkout`, `product-catalog`, `recommendation` |
| `checkout` | `cart`, `currency`, `email`, `flagd`, `payment`, `product-catalog`, `shipping` |
| `cart` | `flagd`, `valkey-cart` |
| `recommendation` | `product-catalog` |
| `shipping` | `quote` |
| `product-catalog` | `astronomy-db` |

### Alerts of the evals
`make alert-sync` copied 169 alerts of 24 and 25 December, and changed nothing when repeated. Filed again from the table they give 33 incidents, each with exactly the alerts that it had in `alert-bridge`.

### Alerts of generated days, compared with the truth
2 to 8 November. The job does not see the truth; only this comparison does.

| | |
|---|---|
| Faults | 21 |
| Found | 18: 14 within 4 minutes, one after 5, and the three `cache_failure` after 14, since they grow slowly |
| Not found | `currency` 2.1 times and `shipping` 2.8 times slower (`cpu_saturation`), `email` with a queue (`kafka_lag`) |
| Incidents without a fault | 0 |
| The broken service is among those with an alert | 18 of 18 |
| It had the first alert | 10 of 18 (alerts of the same minute are in order of the alphabet) |

So the first alert is a weak hint, and the ranker of Phase 3 has something to do.

The first version was worse, and the reasons are kept here:

| Seen | Reason | Now |
|---|---|---|
| 34 incidents without a fault, all `ShopRequestsMissing` for `cart`, `valkey-cart` and `currency` | One trace calls them several times in a row, so the number of calls jumps by chance | Counts traces, at least 30 in five minutes |
| A bad deploy was missed | The old pod still served; only the new one was not ready | Looks at the readiness of each pod, as Prometheus does |
| 3 incidents of `alert-bridge` were one | An alert without an end kept it open | Files alerts in the order of arrival, for 30 minutes per incident |

### Sample queries
As user `agents`, through the port-forward:

| `lakehouse/queries/` | Rows | Seconds |
|---|---|---|
| `fact_service_minute.sql` | 5 | 0.29 |
| `fact_deployment.sql` | 14 | 0.20 |
| `service_dependency_edge.sql` | 20 | 0.09 |
| `fact_alert.sql` | 20 | 0.16 |
| `fact_incident.sql` | 22 | 0.15 |

### Tests
- `tests/spark/test_facts.py`: names of called services, edges against the profile, versions, every alert rule with a made-up fault, thresholds against `shop.yaml`, incidents in any order, and which tables the jobs of gold read.
- `tests/integration/test_spark_on_cluster.py`: the comparisons above, the sample queries, and a second run that changes nothing.

## T47: features and labels, all 90 days
2026-09-21 to 2026-12-19, one pod at a time with 4 threads and 3 GiB, on 29 December. From the first job to the labels: 85 minutes.

| Layer | Minutes in jobs | Per day |
|---|---|---|
| Bronze | 9 | 6 s |
| Silver (`stg_spans` alone 31) | 47 | 31 s |
| Gold | 6 | 4 s |
| Features (`feat_service_window` alone 19) | 22 | 14 s |

| Table | Rows | Size |
|---|---|---|
| `bronze.raw_spans` | | 5.4 GB |
| `bronze.raw_logs`, `raw_metrics` | | 1.8 GB |
| `silver.stg_spans` | 64,585,834 of the generator | 3.4 GB |
| `silver.stg_logs`, `stg_metrics` | 17,404,747 logs | 0.8 GB |
| `silver.stg_calls` | | 0.8 GB |
| `features.feat_service_window` | 2,215,017 | 194 MB |
| `features.feat_incident_candidate` | 1,867 | 2 MB |

SeaweedFS holds 23.5 GB, with the files of the generator and older versions of tables.

### Defects of the generator against silver
| | Generator | Silver |
|---|---|---|
| Spans | 64,585,834 | 64,585,834 |
| Copies removed | 646,472 | 646,472 |
| Logs, without those of `frontend-proxy` | 14,160,660 | 14,160,660 |
| Logs that are still JSON text | 7,064,099 made | 0 left |
| Dead letters | | 0 |

### Nothing from the future
`test_later_data_changes_no_feature` passes. With `live` changed to count records at their own time instead of the time at which they were known, it fails.

### Labels
```
$ make labels
1859 labels in truth.shop.incident_labels
generated faults: 270, caused by a change 151, without 119, of these with a decoy 35
with an incident: 224, broken service among the suspects: 224
suspects of generated incidents whose features show
  a change in the hour before: broken 144 of 274, others 25 of 1585
  a change followed by trouble: broken 94 of 274, others 1 of 1585
  a new log template (15 min): broken 47 of 274, others 21 of 1585
```

| Fault | Of 27 found | Caused by a change |
|---|---|---|
| `bad_deploy` | 27 | 27 |
| `cache_failure` | 27 | 16 |
| `cpu_saturation` | 8 | 10 |
| `crashloop` | 27 | 9 |
| `dependency_down` | 27 | 15 |
| `dns_failure` | 27 | 15 |
| `error_rate` | 27 | 16 |
| `kafka_lag` | 0 | 15 |
| `latency` | 27 | 18 |
| `oom` | 27 | 10 |

The first incident opens 2.7 minutes after the fault (median); for 90% within 11.2 minutes. What this means for Phase 3 is in `docs/features.md`.

### Sample queries
As user `agents`: `feat_service_window.sql` 10 rows in 0.15 s, `feat_incident_candidate.sql` 146 rows in 0.09 s. The first shows `ad` running out of memory from 14:54 on 5 November:

| moment | requests_change_5m | asked_error_ratio_5m | memory_share_5m | minutes_since_change | trouble_after_change |
|---|---|---|---|---|---|
| 14:50 | 0.72 | 0 | 0.59 | NULL | NULL |
| 14:55 | 1.10 | 0 | 0.61 | 1.05 | false |
| 15:00 | 0.29 | 0.58 | 0.96 | 6.05 | true |
| 15:05 | 0.13 | 0.85 | 0.99 | 11.05 | true |
| 15:30 | 1.27 | 0 | 0.59 | 13.75 | false |

### Tests
- `tests/spark/test_features.py`: every kind of feature with made-up records, the point in time, the suspects, and contract against document.
- `tests/spark/test_facts.py`: the jobs of gold and features read nothing but silver and later layers.
- `tests/integration/test_spark_on_cluster.py`: a second run changes no feature; labels join on incident and service, and `agents` gets "Access Denied".
