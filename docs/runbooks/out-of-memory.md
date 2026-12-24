# Out of memory

A container needs more memory than its limit, and the kernel kills it (`OOMKilled`, exit code 137).

## Symptoms
- `memory_saturation` rises towards 1, then drops when the container is killed.
- `restarts` goes up. Logs stop in the middle, without a message about the cause.
- Requests that were in progress fail.

## Check
- `get_service_health` over a long window: steady growth means a leak, a jump means a large request or more load.
- `get_recent_changes`: a new version that needs more memory, or a lower limit.

## Fix
- After a change: `rollback`.
- Memory grows with the load: `scale` to more replicas, so each one holds less.
- A slow leak: `restart` buys time. Tell the team, since the leak remains.
- A higher limit needs a person: it is not an allowed action.

## Verify
- `memory_saturation` stays below 0.9 and there are no new restarts.
