# Evidence P2-02 Telemetry, events and changes reach Kafka

2026-12-25, `kind-opspilot`, profile `data`, 20 simulated users. T38 (`change.events`) follows.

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
