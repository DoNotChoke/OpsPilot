# 0007 — Telemetry on Kafka is OTLP JSON

- **Status:** Accepted
- **Date:** 2026-12-25

## Context
The Kafka exporter of the collector can write OTLP as protobuf or as JSON. Spark and Flink SQL read these topics, and the generator (P2-03) must write the same format, so that synthetic and real data go through one parser.

## Decision
`otel.spans`, `otel.logs` and `otel.metrics` hold **OTLP JSON** (`encoding: otlp_json`). One message is one export request with any number of records in it.

- Spans are keyed by trace id (`partition_traces_by_id`), which also gives one trace per message.
- Logs and metrics are keyed by a hash of their resource attributes. PROJECT §7.1 wanted the service, but the exporter does not offer that. Jobs that need all data of a service together group by it themselves.

## Consequences
- Both engines read the messages with built-in JSON functions. No generated classes, no custom deserializer in PyFlink.
- Messages are several times larger than protobuf. The shop makes about 33 KB of spans per second, so this is no problem locally; the topics compress and are limited by size. Before the `large` profile on EKS it has to be looked at again.
- OTLP JSON writes 64-bit numbers as strings and ids as hex. The parser handles that in one place.

## Alternatives considered
1. **Protobuf:** smaller and faster, but needs descriptors in Spark and a Java format in Flink SQL.
2. **Our own flat format:** easiest to read, but needs one more service between the collector and Kafka.
