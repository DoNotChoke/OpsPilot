# Dependency down

A service cannot reach another service that it needs: the connection is refused, or nothing answers.

## Symptoms
- Calls end in `connection refused`, `unavailable` or a timeout.
- `rate` of the called service falls to 0. Its own numbers show no errors, since no request arrives.
- `get_topology` shows an edge with `calls` 0 that had calls in the last hour.

## Check
- Pods of the called service: not ready or restarting? Then find out why it is down.
- Pods healthy, but no requests arrive: the connection between the two is cut (network partition, firewall).
- Messages about names, such as `no such host`: see DNS failure.

## Fix
- The called service is down after a change: `rollback` there.
- It hangs: `restart` it.
- Both sides are healthy and cannot reach each other: no allowed action helps. Escalate to the platform team.

## Verify
- The edge has calls again. Old connections can hang for two minutes longer.
