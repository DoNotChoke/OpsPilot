# Kafka consumer lag

Messages arrive faster than a consumer handles them, so they wait in the topic.

## Symptoms
- The lag of a consumer group keeps growing.
- Results appear late, for example orders or notifications, while the services that write to the topic look healthy.
- No errors at the caller, because it does not wait for the consumer.

## Check
- Is the consumer running? No logs and no CPU use mean that it is stuck or stopped.
- Is it slow? Look at its CPU, and at the service or database it writes to.
- Does the producer send more than usual?
- `get_recent_changes` for the consumer.

## Fix
- The consumer is stuck: `restart` it. It goes on from its last committed position.
- It is healthy but too slow: `scale` it, up to the number of partitions. More replicas than partitions stay idle.
- It became slow with a new version or flag: undo that.

## Verify
- The lag shrinks. Working off the waiting messages takes time.
