# Evidence P0-05 — Observability core (2026-12-22)

Environment: kind `opspilot` (Kubernetes v1.37.0, arm64) on OrbStack, branch `feat/P0-05-observability`.

## 1. `make up PROFILE=core` on an empty cluster (5m17s, including image pulls)
```text
waiting for: kube-prometheus-stack: Synced/Degraded
All 5 applications Synced/Healthy: kube-prometheus-stack, loki, otel-collector, root-core, tempo
make up PROFILE=core  5.36s user 1.35s system 2% cpu 5:16.81 total
```
Down and up again with warm images: 33 s and 51 s. Metrics written before `make down` were still queryable afterwards.

## 2. Requests: 2.93 GiB (target ≤ 4 GiB without the shop)
```text
Profile: core (budget 6.0 GiB)

NAMESPACE                 PODS      REQUESTS
observability                9       2056 Mi
argocd                       4        656 Mi
kube-system                  8        290 Mi
local-path-storage           1          0 Mi
--------------------------------------------
TOTAL                       22      2.93 GiB / 6.0 GiB (49%) OK
```
`observability` takes 2056 Mi. The plan estimated ~1.5 GiB for the metrics part alone; Grafana and the ArgoCD controller were raised to match measured usage.

## 3. Telemetry end to end: `make test-int`
One trace across `smoke-frontend` → `smoke-backend`, one log and one metric go in through the Collector and are read back from each backend.
```text
$ uv run pytest -m integration -v
tests/integration/test_observability.py::test_metric_reaches_prometheus PASSED
tests/integration/test_observability.py::test_log_reaches_loki_with_trace_id PASSED
tests/integration/test_observability.py::test_trace_reaches_tempo PASSED
tests/integration/test_observability.py::test_service_graph_has_the_edge PASSED
tests/integration/test_observability.py::test_cluster_dashboard_metrics_exist PASSED
tests/integration/test_observability.py::test_grafana_reaches_datasource[datasources/uid/prometheus/health] PASSED
tests/integration/test_observability.py::test_grafana_reaches_datasource[datasources/uid/loki/health] PASSED
tests/integration/test_observability.py::test_grafana_reaches_datasource[datasources/uid/tempo/health] PASSED
tests/integration/test_observability.py::test_grafana_reaches_datasource[alertmanager/alertmanager/api/v2/status] PASSED
======================= 9 passed, 85 deselected in 2.60s =======================
```

## 4. Grafana
"Kubernetes / Compute Resources / Cluster" has data:

![Cluster dashboard](cluster-dashboard.png)

Tempo service graph with the smoke edge:

![Service graph](service-graph.png)

## 5. Scrape targets and alerts
All 15 active targets were `up`. After startup only `Watchdog` fires, which is intended.
