# change-publisher

Writes what changes in the shop to the Kafka topic `change.events`: deploys, settings, feature flags and scalings, whoever made them. Consumers such as the Flink job `change_cep` match them with symptoms. It is part of profile `data` and runs in the namespace `opspilot`.

## How it works
```
Deployments, flagd-config ──every 5 s──► compare with the last snapshot ──► queue ──► change.events
```
- The comparison is `services/common/changes.py`, the same code that answers `get_recent_changes` in `opsdata-mcp`. So an agent and a stream job see the same change with the same words.
- It only sees the state of the shop, never who changed it or why (ADR 0010). The injector writes nothing to Kafka. A fault of Chaos Mesh changes no setting and gives no message.
- The key is the target. The timestamp of the message is the time of the change, also when it was sent late.
- Values of environment variables are never written, only their names.

| Situation | What happens |
|---|---|
| Kafka is away | Changes wait in memory and are sent in order when it is back |
| The publisher restarts | It reads the time of the last message, and sends only later deploys and settings that Kubernetes still shows, and flags that are not `off` |
| The topic is empty | It starts with all deploys that Kubernetes still shows |

## Run
```bash
make up PROFILE=data
make build SVC=change-publisher     # after a code change: build, load, restart
kubectl -n opspilot logs deploy/change-publisher | grep published
uv run pytest -m integration tests/integration/test_change_events.py
```

## Settings
| Variable | Default |
|---|---|
| `CHANGE_PUBLISHER_KAFKA_BOOTSTRAP` | `events-kafka-bootstrap.kafka:9092` |
| `CHANGE_PUBLISHER_TOPIC` | `change.events` |
| `CHANGE_PUBLISHER_NAMESPACE` | `shop` |
| `CHANGE_PUBLISHER_INTERVAL_SECONDS` | `5` |

Its Role can read Deployments, ReplicaSets and the one ConfigMap `flagd-config` in `shop`, nothing else. Metrics: `change_publisher_sent_total` by kind, `change_publisher_failed_total` by step (`look`, `deliver`).

## Limitations
- While the publisher itself is down it misses scalings and flags that went back to `off`. Kubernetes keeps no history of them. A restart takes a few seconds.
- After a restart a flag's old value is `unknown`, and a deploy within 5 s after the last message is taken for the same one.
- Two changes of one object within 5 s are seen as one.
- If Kafka stores a message but its answer is lost, the change can come twice. Consumers must remove duplicates, as for all topics.
