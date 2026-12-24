# Network latency

The network between two services is slow. Callers wait, although the called service answers quickly.

## Symptoms
- Callers measure a much higher latency (`p99_ms`) than the service itself (`server_p99_ms`).
- In traces, `waited_ms` is far above `duration_ms` for the same call.
- Every call has about the same extra delay. CPU, memory and logs look normal.

## Check
- `get_topology`: is only one edge slow, or all calls to and from a service?
- `get_recent_changes`: usually shows nothing, which supports this diagnosis.

## Fix
- No allowed action repairs a network. `restart`, `scale` and `rollback` change the pods, not the path between them.
- Escalate to the platform team. Name the two services and compare both latencies.

## Verify
- Caller and service measure nearly the same latency again.
