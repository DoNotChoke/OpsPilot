# Kafka and topic contracts

Kafka carries telemetry, changes and alerts from the cluster to Flink and Spark. It is part of the data profiles (ADR 0009). It only transports: what must stay is written to the lakehouse.

```bash
make up PROFILE=data    # Strimzi, one broker, all topics
make kafka-smoke        # write one message per topic and read it back
```
Address inside the cluster: `events-kafka-bootstrap.kafka:9092`, without TLS or login.

## Contracts
| File | Content |
|---|---|
| `contracts/registry.json` | Schema, key and dead-letter topic of each topic. A name can end in `*` |
| `contracts/topics/<topic>.schema.json` | What a message must look like |
| `contracts/topics/examples/<topic>.json` | Key and message that fit; also what `make kafka-smoke` sends |
| `scripts/topics.py` | `problems(topic, key, message)`: why a message breaks its contract |

- `otel.*` and `k8s.events` are OTLP JSON (ADR 0007). The shape was taken from the pinned collector: 64-bit numbers are text, and empty fields are missing, for example `kind`, `severityNumber` or `status.code`.
- These schemas allow unknown fields, since OTLP grows. Our own formats (`change.events`, `alerts`, `*.dlq`) do not. So nothing about an injected fault can slip into `change.events`.
- `k8s.events` accepts only the namespace `shop`.
- A key is part of the contract where consumers rely on it: `trace_id`, `target`, `fingerprint`.
- `itsm.public.*` gets its topics with Debezium (P2-09).

To add a topic: schema, example and registry entry, then the `KafkaTopic` and its `.dlq` in `infra/k8s/kafka/topics.yaml` (with `topicName` if the topic has an underscore, which Kubernetes does not accept in a name), and a row in PROJECT §7.1. `tests/test_topics.py` fails if one is missing.

## Who writes
While profile `data` is up, the collector gets `observability/values/otel-collector-kafka.yaml` on top of its normal values. Without it nothing refers to Kafka. The first four topics come from the collector.

| Topic | From |
|---|---|
| `otel.spans`, `otel.logs` | Everything the shop sends by OTLP, the same that Tempo and Loki get. One message per trace, or per set of resource attributes |
| `otel.metrics` | The OTLP metrics, and for the shop's containers CPU and memory (`kubelet_stats`) and restarts and limits (`k8s_cluster`). These extra metrics go only to Kafka, since Prometheus has them already |
| `k8s.events` | New events of the namespace `shop` (`k8s_objects`) |
| `change.events` | `change-publisher`, which watches the shop (`docs/change-publisher.md`) |
| `features.service_window`, `otel.spans.dlq` | Flink, profile `data-stream` (`docs/streaming.md`) |

- The keys of logs and metrics are 16 raw bytes, not text. Read them as bytes.
- If Kafka is away, the collector's messages wait for up to 5 minutes or 30 MB per signal and are dropped after that. Prometheus, Loki and Tempo have queues of their own and notice nothing.
- A message can come twice, because the collector sends again when an answer is missing. Whoever reads must remove duplicates.
- The shop fills about 65 MB per hour, compressed. So `otel.spans` keeps about a day and a half.

The generator (`docs/generator.md`) writes the same lines to files, not to Kafka.

The collector gets a ClusterRole for this: read only, without secrets and config maps.

## Who reads
`make spark JOB=raw_shop` copies everything new to the bronze tables of the lakehouse (`docs/lakehouse.md`, ADR 0011). In profile `data-stream`, Flink reads `otel.spans` all the time (`docs/streaming.md`).

Kafka's own command line tools start a Java of 100 MB in the broker's pod and count towards its limit. Run one at a time; five at once got the broker killed.

## Settings
| Setting | Local | EKS |
|---|---|---|
| Brokers | 1, also controller | 3 |
| Replication / `min.insync.replicas` | 1 / 1 | 3 / 2 |
| Retention | By size, at most about 4 GiB together on a 6 GiB volume; 7 days | By size and time |
| Memory | Broker 1 GiB (heap 512 MiB), operator 320 MiB, topic operator 192 MiB | |

- Topics are never created automatically.
- `make down PROFILE=data` deletes the volume. A new cluster has a new id and could not use the old one. Changing between `data`, `data-stream` and `data-batch` keeps it.
- Topics have no finalizers, because ArgoCD removes the operator at the same time and they would never go away.
- Messages of `make kafka-smoke` stay in the topics. They name the service `opspilot-smoke`, so that jobs can leave them out.
