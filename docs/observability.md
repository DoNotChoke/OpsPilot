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

## Configuration
| What | Where |
|---|---|
| Chart, version, namespace | `infra/argocd/apps/values.yaml` |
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
