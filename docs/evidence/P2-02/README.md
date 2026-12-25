# Evidence P2-02 Telemetry, events and changes reach Kafka

2026-12-25, `kind-opspilot`, profile `data`, 20 simulated users.

## Real messages (T37)
`tests/integration/test_telemetry_kafka.py`, 5 passed:
- 200 messages of `otel.spans`, 60 of `otel.logs` and 150 of `otel.metrics` fit their contracts. For spans that includes the key: it is the one trace id in the message.
- For at least 15 pods of the shop, memory, CPU time and restarts from `otel.metrics` agree in total with Prometheus within 5%.
- An event written to the namespace `shop` arrives in `k8s.events`; one written to `default` at the same time does not.

## Kafka stands still for a minute
The broker's process was stopped with SIGSTOP for 58 s. Records that each exporter sent (`otelcol_exporter_sent_*`):

| Exporter | 58 s before | 58 s without Kafka | 40 s after |
|---|---|---|---|
| Tempo | 5004 | 5334 | 3071 |
| Loki | 1342 | 1451 | 869 |
| Prometheus | 775 | 810 | 319 |
| Kafka | 8627 | 449 | 13627 |

Nothing was refused at the receivers and nothing dropped. About 3 MB waited in the queues, and they were empty 40 s later. The collector used 190 to 206 MiB of its 384 MiB all the time.

## Without Kafka
```
$ make down PROFILE=data
profile data is down (profiles it includes stay up)
$ kubectl -n observability get cm otel-collector -o yaml | grep -ci kafka
0
$ kubectl get clusterrole otel-collector
Error from server (NotFound)
```
The new pod of the collector logged no error. The first try stopped with a `KeyError` before it deleted anything: Kubernetes leaves out empty Helm parameters. It has a test now.

## Changes of the shop (T38)
`tests/integration/test_change_events.py`, 2 passed:
- A flag, a scaling, a new environment variable and a restart, all made with `kubectl`, were in `change.events` after at most 8 s.
- S05 and S06 were injected. Their start and end arrive as `deploy` of `currency` and `flag` of `paymentFailure` (`off -> 50%`, `50% -> off`), and fit the contract. No key, header or value has a scenario id, an injection id, a fault type, or a word like "chaos" or "inject".

The bad moments, by hand:

| What | Result |
|---|---|
| `email` restarted while the publisher was scaled to 0 | After its start exactly this one change was sent. All older ones, which Kubernetes still shows, were not repeated |
| Broker stopped with SIGSTOP for 36 s, three changes meanwhile | All three arrived once, in order, within 20 s after it went on, with the time of the change |

`opsdata-mcp`, started from this branch against the cluster, reports the same changes in `get_recent_changes`; its unit tests pass unchanged. Its own integration tests need profile `agent`, which does not run next to `data`, so they were not run again.

The pod uses 71 MiB and requests 96 MiB. Profile `data` is at 5.85 of 12 GiB.

## Lag for 15 minutes
One consumer group read all five topics; its lag was taken every minute, 16 times. A replica of `image-provider` was added or removed every three minutes.

| Topic | Messages written meanwhile | Lag: lowest to highest | Mean, first 8 / last 8 |
|---|---|---|---|
| `otel.spans` | 47065 | 124 to 356 | 203 / 248 |
| `otel.logs` | 6852 | 7 to 43 | 20 / 33 |
| `otel.metrics` | 6108 | 0 to 1 | 0 / 0 |
| `k8s.events` | 24 | 0 to 6 | 2 / 1 |
| `change.events` | 5 | 0 | 0 / 0 |

The lag goes up and down but does not grow: at 52 spans per second the highest value is 7 seconds of traffic, and the last value is close to the first. The consumer commits its position every 5 seconds, so a few seconds of lag are always shown.
