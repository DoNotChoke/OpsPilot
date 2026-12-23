# opsdata-mcp

Read-only MCP tools over the operational data of the shop. Part of profile `agent`, namespace `opspilot`. Agents reach it at `http://gateway.agentgateway:8080/mcp/opsdata`, with their gateway key.

| Tool | Answers | State |
|---|---|---|
| `get_service_health(service, window="15m")` | How is a service doing, and is that unusual? | Works |
| `get_topology`, `get_recent_changes` | Who calls whom; what changed | T20 |
| `search_logs`, `get_trace_exemplars` | Logs and example traces | T21 |

## get_service_health
Fields: `contracts/service_health.schema.json`. `null` means there is no data.

- **Latency has two sides.** `p50_ms` and `p99_ms` are what the callers waited; `server_p99_ms` is the service's own work. In S01 the first is 800 ms and more, the second does not change: the fault is in between.
- **`anomaly_score`** compares the window with the median of the hour before it, so one short fault does not become "normal". Per signal: `1 - (normal + noise) / value`, so 0 is normal and 0.5 is twice the normal value. The result is the highest signal, named in `anomaly_signal`. Lost traffic counts, more traffic does not. The noise allowed per signal is `NOISE` in `backends/prometheus.py`.
- A wrong service name returns the list of valid ones.

Sources: Tempo's service graph (traffic, errors, latency), kube-state-metrics (restarts, readiness, limits) and cAdvisor (CPU, memory).

## Run and configure
```bash
make build SVC=opsdata-mcp        # after a code change: build, load, restart
kubectl -n opspilot logs deploy/opsdata-mcp
```

| Variable | Default |
|---|---|
| `OPSDATA_PROMETHEUS_URL` | `http://kps-prometheus.observability:9090` |
| `OPSDATA_NAMESPACE` | `shop` |
| `OPSDATA_PORT`, `OPSDATA_LOG_LEVEL` | `8000`, `INFO` |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | Not set: no traces. The chart sets the collector |

Metrics at `/metrics`: `mcp_tool_duration_seconds{tool,outcome}`. Each call writes one JSON log line with its `trace_id`, but not its arguments.

## Limitations
- The score is a simple rule, not a model. If the same service was faulty for more than half of the last hour, the fault counts as normal. After a fault ends, its last minutes stay in the window, so services still score high for up to one window (P1-10 needs a cool-down).
- When a service is gone completely, the service graph has no calls to it. It then shows as lost traffic (`rate`), while the errors appear at its callers.
- `cpu_saturation` is only known for services with a CPU limit: `ad` and `recommendation`.
- Metrics arrive up to a minute late. Short windows (under 3m) may be empty.
- The server itself does not check keys. The gateway does, but a pod in the cluster can call the server directly. Acceptable for read-only data; `action-mcp` must close this (P1-05).
