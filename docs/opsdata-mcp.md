# opsdata-mcp

Read-only MCP tools over the operational data of the shop. Part of profile `agent`, namespace `opspilot`. Agents reach it at `http://gateway.agentgateway:8080/mcp/opsdata`, with their gateway key.

| Tool | Answers | Source |
|---|---|---|
| `get_service_health(service, window="15m")` | How is a service doing, and is that unusual? | Prometheus |
| `get_topology(service, depth=1, window="15m")` | Who calls it, whom does it call, and how do those calls go? | Tempo's service graph in Prometheus |
| `get_recent_changes(service=None, since="1h")` | What was deployed, configured, scaled or switched? | Kubernetes API |
| `search_logs(service, query=None, window="15m", limit=50)` | What do the logs say? | Loki |
| `get_trace_exemplars(service, window="15m", only_errors=True, limit=5)` | Which requests failed or were slow, and where? | Tempo |

The fields of each answer are explained in `contracts/`. A wrong service name returns the list of valid ones. Answers are kept for 15 seconds, errors are not.

## get_service_health
`null` means there is no data.

- **Latency has two sides.** `p50_ms` and `p99_ms` are what the callers waited; `server_p99_ms` is the service's own work. In S01 the first is 800 ms and more, the second does not change: the fault is in between.
- **`anomaly_score`** compares the window with the median of the hour before it, so one short fault does not become "normal". Per signal: `1 - (normal + noise) / value`, so 0 is normal and 0.5 is twice the normal value. The result is the highest signal, named in `anomaly_signal`. Lost traffic counts, more traffic does not. The noise allowed per signal is `NOISE` in `backends/prometheus.py`.

Sources: Tempo's service graph (traffic, errors, latency), kube-state-metrics (restarts, readiness, limits) and cAdvisor (CPU, memory).

## get_topology
Edges come from the last hour, their numbers from the window. An edge with `calls: 0` went silent: that is how a cut connection (S09) shows. Only services of the shop appear.

## get_recent_changes
Kubernetes keeps no history of ConfigMaps and scalings. The server therefore looks at the Deployments and at `flagd-config` every 5 seconds and remembers the differences.

- `deploy` is another image or a restart, `config` other settings of a Deployment, `scale` the replicas, `flag` a feature flag.
- Flags are included for every service, because Kubernetes does not know which service a flag affects.
- Values of environment variables are never shown, only their names. Nor is it shown who made a change: the name of the client would give an injected fault away.
- After a restart of the server, older deploys are read from the ReplicaSets, and flags that are on are listed as `unknown -> ...`. Older scalings are lost.
- If the server has not seen the shop for a minute, the tool returns an error, not an empty list.

## search_logs
`query` is plain text, found in any case. It is escaped twice, as a pattern and as a LogQL string; a property test covers any input.

- Lines that differ only in words with a digit share a `template_id` and are one entry with a `count`.
- Errors and warnings are read separately from other lines, 500 of each, so they cannot be crowded out. `scanned` is the number of lines read.

## get_trace_exemplars
`path` goes from the entry of the request to the deepest failed call, or to where most of the time went. Per service, `duration_ms` is the time inside it, with its own calls, and `waited_ms` what its caller waited; a large gap is the network.

- Two sources of noise are removed: the load generator, whose traces hold many requests, and the streams to flagd, which always end with an error after ten minutes.
- Spans are read with one TraceQL search. Reading whole traces by id used ten times the memory and got Tempo killed. `GOMEMLIMIT` and `max_spans_per_span_set` in `observability/values/tempo.yaml` belong to this.

## Run and configure
```bash
make build SVC=opsdata-mcp        # after a code change: build, load, restart
kubectl -n opspilot logs deploy/opsdata-mcp
```

| Variable | Default |
|---|---|
| `OPSDATA_PROMETHEUS_URL` | `http://kps-prometheus.observability:9090` |
| `OPSDATA_LOKI_URL`, `OPSDATA_TEMPO_URL` | `http://loki.observability:3100`, `http://tempo.observability:3200` |
| `OPSDATA_KUBERNETES_URL` | `https://kubernetes.default.svc` |
| `OPSDATA_NAMESPACE` | `shop` |
| `OPSDATA_CACHE_SECONDS` | `15` |
| `OPSDATA_PORT`, `OPSDATA_LOG_LEVEL` | `8000`, `INFO` |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | Not set: no traces. The chart sets the collector |

The pod may read Deployments, ReplicaSets and the ConfigMap `flagd-config` in `shop`. It cannot read Secrets or events, or change anything.

Metrics at `/metrics`: `mcp_tool_duration_seconds{tool,outcome}`. Each call writes one JSON log line with its `trace_id`, but not its arguments.

## Limitations
- Changes are kept in memory. With more than one replica, each would know its own; the chart runs one.
- Changes to ConfigMaps other than `flagd-config` are not seen.
- Changes of an earlier fault stay in the answer until `since` has passed (P1-10).
- `astronomy-db`, `valkey-cart` and `flagd` have no traces of their own here, and no logs. Ask for their callers.
- A request that never reached a service is not in that service's traces, only in those of its callers.
- The score is a simple rule, not a model. If the same service was faulty for more than half of the last hour, the fault counts as normal. After a fault ends, its last minutes stay in the window, so services still score high for up to one window (P1-10 needs a cool-down).
- When a service is gone completely, the service graph has no calls to it. It then shows as lost traffic (`rate`), while the errors appear at its callers.
- `cpu_saturation` is only known for services with a CPU limit: `ad` and `recommendation`.
- Metrics arrive up to a minute late. Short windows (under 3m) may be empty.
- The server itself does not check keys. The gateway does, but a pod in the cluster can call the server directly. Acceptable for read-only data; `action-mcp` must close this (P1-05).
