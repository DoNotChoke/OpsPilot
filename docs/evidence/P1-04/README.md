# Evidence P1-04 opsdata-mcp

In progress: contracts, `make build` and `get_service_health` (T19). Topology and changes follow in T20, logs and traces in T21.

## A network delay is visible (S01, 2026-12-23)
`get_service_health("payment", "3m")` during S01. The callers wait 1.2 s, the service itself needs 3.7 ms, so the fault is between them:
```json
{"service":"payment","window":"3m","rate":0.261,"error_ratio":0.0,"p50_ms":1200.0,"p99_ms":1592.0,"server_p99_ms":3.7,"restarts":0,"unready_pods":0,"cpu_saturation":null,"memory_saturation":0.72,"anomaly_score":0.91,"anomaly_signal":"p99_ms"}
```

## Each fault is named by the right signal
Faults from `make chaos`, window 3m. The final code was applied to the stored metrics at the end of each fault.

| State | Target | Score | Signal | Other services |
|---|---|---|---|---|
| Healthy | none | | | at most 0.05 (17 services) |
| S01 network delay | payment | 0.91 | `p99_ms` | callers `checkout`, `frontend`, `frontend-proxy` 0.90 to 0.91; others at most 0.07 |
| S05 bad deploy | currency | 0.50 | `unready_pods` | `checkout` 0.70 and `payment` 0.69 by `error_ratio`; others at most 0.19 |
| S06 payment errors | payment | 0.98 | `error_ratio` | `checkout` 0.98, `frontend-proxy` 0.62, `frontend` 0.60, `email` 0.38 (lost traffic); others at most 0.25 |
| S08 CPU | ad | 0.90 | `cpu_saturation` | at most 0.02 |

S05 started 3 s after S06 ended, so its window still holds the last payment errors: the target is not the highest score there. Faults need a cool-down of at least one window (P1-10).

## A short fault does not become normal
S01 ran twice within about 15 minutes. Score at the same moment of the second run, with the first and the final baseline:

| Service | p99 now | Whole hour (first version) | Median of the hour (final) |
|---|---|---|---|
| payment | 1592 ms | usual 12800 ms, score 0.0 | usual 99 ms, score 0.91 |
| checkout | 1592 ms | usual 12800 ms, score 0.0 | usual 99 ms, score 0.91 |
| frontend | 1454 ms | usual 100 ms, score 0.9 | usual 99 ms, score 0.9 |

The usual 99 ms is Tempo's old smallest bucket: that hour began before the buckets became finer.

## Image and pod
`make build SVC=opsdata-mcp` builds `linux/arm64` and `linux/amd64`, loads the arm64 image into kind and restarts the pod (31 s the first time, 10 s later). After the image was removed from the node, `scripts/build.py --missing` loaded it again.

```
resources: {"limits":{"memory":"256Mi"},"requests":{"cpu":"20m","memory":"128Mi"}}
TOTAL                       54      5.77 GiB / 11.0 GiB (52%) OK
```

## Logs and traces
One JSON line per call, without its arguments:
```json
{"ts": "2026-12-23T11:38:12.636+00:00", "level": "INFO", "logger": "services.common.app", "message": "tool call", "tool": "get_service_health", "outcome": "ok", "duration_ms": 5.7, "trace_id": "ececaa100ba6a0c4eaa9ceb4c85822ef"}
```
The integration test finds the trace gateway → `tools/call get_service_health` in Tempo.

## Tests
- `make lint typecheck test`: 270 passed.
- `make test-int`: 95 passed in 6:51.
- `test_gateway.py` and `test_opsdata.py` twice in a row: 16 passed each time.
