# Evidence P1-04 opsdata-mcp

The first sections are about `get_service_health` (T19), the ones after "Logs and traces" about the other four tools (T20, T21).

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

## The other four tools during S01, a slow network to payment
Asked 70 s after the injection, window 2m.

`get_topology("checkout")` shows which of its calls is slow:

| Edge | Calls | p99 ms |
|---|---|---|
| frontend → checkout | 34 | 1580.0 |
| checkout → cart | 69 | 22.8 |
| checkout → currency | 91 | 9.5 |
| checkout → email | 34 | 24.1 |
| checkout → payment | 31 | 1582.0 |
| checkout → product-catalog | 59 | 37.0 |
| checkout → shipping | 64 | 9.6 |

`get_trace_exemplars("payment", only_errors=false)`, slowest request. The gap between the last two numbers is the network:

| Service | Operation | Inside ms | Caller waited ms | Error |
|---|---|---|---|---|
| frontend-proxy | ingress | 1245.5 |  |  |
| frontend | POST /api/checkout | 1245.2 | 1245.4 |  |
| checkout | oteldemo.CheckoutService/PlaceOrder | 1229.5 | 1231.7 |  |
| payment | grpc.oteldemo.PaymentService/Charge | 0.3 | 1187.4 |  |

## The same tools during S06, a flag that makes payments fail
`get_recent_changes("payment")`, newest entry:
```json
{"ts": "2026-12-23T16:52:38Z", "kind": "flag", "target": "paymentFailure", "detail": "off -> 50%"}
```
`search_logs("checkout")`, first entry of 6:
```json
{"ts": "2026-12-23T16:53:24.973Z", "level": "error", "template_id": "1fe75503", "count": 11, "message": "failed to charge card: could not charge the card: rpc error: code = Unknown desc = Payment request failed. Invalid token. demo.user_context.loyalty_level=gold"}
```
`get_trace_exemplars("checkout")`: `payment charge: Payment request failed. Invalid token. demo.user_context.loyalty_level=gold`

| Service | Operation | Inside ms | Caller waited ms | Error |
|---|---|---|---|---|
| frontend-proxy | ingress | 42.3 |  | yes |
| frontend | POST /api/checkout | 41.1 | 42.0 | yes |
| checkout | oteldemo.CheckoutService/PlaceOrder | 36.7 | 39.2 | yes |
| payment | grpc.oteldemo.PaymentService/Charge | 0.6 | 6.9 | yes |

## Changes
The integration test makes three changes and finds each with the right kind, target and time: flag `imageSlowLoad` `off -> 5sec`, `image-provider` `replicas 1 -> 2`, and the image of `currency` (S05). The answers contain none of `chaos`, `inject`, `scenario`.

ServiceAccount `opsdata-mcp` in `shop`: list Deployments and ReplicaSets and get `flagd-config`: yes. Get Secrets, list events, delete pods: no.

## Speed
60 calls per tool, one after another, each with other arguments so that the cache does not help. Milliseconds from the client through a port-forward; the target is a p95 below 500.

| Tool | p50 | p95 | Max | Largest answer, kB |
|---|---|---|---|---|
| `get_service_health` | 8 | 22 | 41 | 0.2 |
| `get_topology` | 7 | 15 | 17 | 1.7 |
| `get_recent_changes` | 1 | 2 | 2 | 0.4 |
| `search_logs` | 30 | 53 | 63 | 1.9 |
| `get_trace_exemplars` | 68 | 100 | 111 | 3.5 |

## Tempo survives the trace tool
The first version read each trace by id. It took Tempo to its limit of 1 GiB, and Kubernetes killed it. Three clients calling without pause:

| Version | p95, 1 client | p95, 3 clients | Peak memory of Tempo | Restarts |
|---|---|---|---|---|
| Whole traces, no memory limit for Go | | | over 1024 MB | killed |
| Whole traces, two at a time, `GOMEMLIMIT` | 594 ms | 1750 ms | 755 MB | 0 |
| One search for all spans (final) | 94 ms | 191 ms | 724 MB | 0 |

## Tests
- `make lint typecheck test`: 335 passed.
- Integration tests, run by module: 112 passed. Two failed at first and passed after a fix: `test_every_service_has_span_metrics`, because the Mac had slept (L9; `quote` restarted), and the S03 test, because it waited 90 s for a recovery that can take 135 s (now 180 s).
