# Observability (profile `core`)

Metrics, logs and traces for everything on the cluster, in namespace `observability`. Agents will query these backends to diagnose incidents.

## Data flow
```text
apps ──OTLP──> otel-collector ─┬─ metrics (OTLP) ──> Prometheus ──> Alertmanager
                               ├─ logs    (OTLP) ──> Loki
                               └─ traces  (OTLP) ──> Tempo ── service graph, span metrics ──> Prometheus
Kubernetes (kubelet, kube-state-metrics, node-exporter) ──scrape──> Prometheus
Grafana reads Prometheus, Loki, Tempo and Alertmanager
```

## Endpoints (inside the cluster, add `.observability` from other namespaces)
| Service | Port | Use |
|---|---|---|
| `otel-collector` | 4317 gRPC, 4318 HTTP | The only place apps send telemetry |
| `kps-prometheus` | 9090 | PromQL; also `/api/v1/otlp` and `/api/v1/write` receivers |
| `kps-alertmanager` | 9093 | Alerts |
| `loki` | 3100 | LogQL, `/otlp` receiver |
| `tempo` | 3200 | TraceQL and trace lookup |
| `grafana` | 80 | UI |

## Use it
```bash
make up PROFILE=core
make port-forward        # Grafana :3000, Prometheus :9090, Alertmanager :9093
make grafana-password    # user: admin
make test-int            # sends OTLP through the Collector and checks every backend
```
- **Cluster metrics:** dashboard "Kubernetes / Compute Resources / Cluster".
- **Shop health:** dashboard "Shop RED" (rate, errors, p50/p99 per service), built on Tempo's `traces_spanmetrics_*` metrics.
- **What a fault does:** dashboard "Shop impact" (orders per minute, call time seen by the caller, restarts, containers not ready, CPU, memory).
- **Service graph:** Explore → Tempo → Service Graph. The raw metric is `traces_service_graph_request_total{client,server}`.
- **Logs of a service:** `{service_name="<name>"}` in Loki. `trace_id` is structured metadata and links to the trace; a span links back to its logs.
- **Metric labels:** `service.name` becomes both `job` and `service_name`.

## Alerts of the shop
`observability/rules/shop.yaml`. Every alert has the labels `service`, `signal`, `severity` and `namespace="shop"`. Nothing in an alert tells that a fault was injected. Prometheus evaluates every 30 s and sends firing alerts to Alertmanager. In profile `agent` that passes them on to `alert-bridge`, which starts the commander (`docs/alert-bridge.md`).

| Alert | `signal` | Fires when | Severity |
|---|---|---|---|
| `ShopRequestErrors` | `errors` | More than 5% of the requests fail, for 30 s | critical |
| `ShopRequestsSlow` | `latency` | p99 above 200 ms and above 3 times the usual, for 30 s | warning |
| `ShopRequestsMissing` | `traffic` | Less than 40% of the usual requests arrive, for 30 s. Only services with more than 0.1 requests per second | critical |
| `ShopPodsUnavailable` | `availability` | A pod of the Deployment is not available, for 1 minute | critical |
| `ShopContainerRestarted` | `restarts` | A container restarted in the last 3 minutes | warning |
| `ShopCpuSaturated` | `cpu` | More than 80% of the CPU limit, for 1 minute. Only `ad` and `recommendation` have such a limit | warning |
| `ShopMemorySaturated` | `memory` | More than 95% of the memory limit, or more than 70% and 1.5 times the usual, for 30 s | warning |

**Why these rules look the way they do**
- **Latency and errors come from the service graph**, which measures at the caller. The spans of a service do not show a slow network in front of it.
- **"Usual" is the median of an hour that ended 5 minutes ago**, so a fault shorter than half an hour does not become usual.
- **Missing requests are a symptom of their own.** A request that hangs is in no metric until it ends.
- **Calls to `flagd` are left out.** They are long streams: always slow, and one error whenever a client reconnects.
- **A restart of Tempo or the Collector looks like a shop without traffic.** `ShopRequestsMissing` waits until both have run for 5 minutes.
- **Request rates use 2 minutes.** With 1 minute, normal traffic of 20 users already looks like gaps.

```bash
brew install prometheus              # for promtool; no need to start the service
uv run pytest tests/test_alert_rules.py
make port-forward                    # then http://localhost:9090/alerts
```
To change a limit, change the rule and its test, push, and run `make up PROFILE=core`. Prometheus loads new rules after one to two minutes.

## Configuration
| What | Where |
|---|---|
| Chart, version, namespace | `infra/argocd/apps/values.yaml` |
| Alert rules | `observability/rules/`; loaded from any `PrometheusRule` in the cluster |
| Dashboards | `observability/dashboards/`; add the JSON file to `kustomization.yaml` |
| Settings and requests/limits | `observability/values/<component>.yaml` |
| Grafana admin password | Secret `grafana-admin`, generated once by `make up`; never in git |

Prometheus, Loki and Tempo keep 2 days of data on 5 GiB volumes. The volumes and the Grafana Secret survive `make down`; `make cluster-down` deletes them.

## Limitations
- Only logs sent over OTLP reach Loki. Container stdout is not collected.
- One replica of everything and local filesystem storage: fine for kind, not for production.
- Scraping of etcd, scheduler, controller-manager and kube-proxy is off, because kind binds them to localhost.
- Dashboard edits made in the Grafana UI are lost when the pod restarts. Keep dashboards in git.
- "CPU Limits Commitment" shows no data, because OpsPilot workloads set memory limits only.
- The Tempo chart also opens Jaeger receiver ports; nothing uses them.
