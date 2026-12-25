# Evidence P2-01 Kafka + contracts

2026-12-25, `kind-opspilot`.

## Switching from `agent` to `data`
The 47 postmortems were copied to `data/backup/` first (`docs/gitops.md`). The database of kagent and `action-mcp` stayed.
```
$ make down PROFILE=agent
$ make up PROFILE=data
All 11 applications Synced/Healthy: alert-rules, dashboards, kafka, kube-prometheus-stack, loki, otel-collector, otel-demo, root-core, root-data, strimzi, tempo
$ kubectl -n kafka get pods
NAME                                        READY   STATUS    RESTARTS   AGE
events-broker-0                             1/1     Running   0          2m19s
events-entity-operator-6d7b98bcc4-kt524     1/1     Running   0          27s
strimzi-cluster-operator-678584d4df-8v9fg   1/1     Running   0          3m10s
```
All 13 `KafkaTopic`s are ready.

## Produce and consume
```
$ make kafka-smoke
ok   otel.spans
ok   otel.logs
ok   otel.metrics
ok   k8s.events
ok   change.events
ok   alerts
```
Each message is checked against its contract, written, read back and compared with key and value. `tests/test_topics.py` shows that 17 kinds of broken messages, wrong keys and random JSON are refused. `tests/integration/test_kafka.py`: the broker has exactly the topics of the registry, and a topic that is not in it is not created.

## Memory
```
$ make status
Profile: data (budget 12.0 GiB)
kafka                        3       1536 Mi
TOTAL                       42      5.76 GiB / 12.0 GiB (48%) OK
```
| Pod | Requested | Used right after the start |
|---|---|---|
| Broker | 1024 MiB | 700 MiB |
| Topic operator | 192 MiB | 156 MiB |
| Strimzi operator | 320 MiB | 248 MiB |
