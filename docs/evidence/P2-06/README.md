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
