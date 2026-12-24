# Cache failure

A cache is empty, unreachable or not used. Every request does the full work.

## Symptoms
- Latency rises. The service or database behind the cache gets many more requests than usual.
- Memory or CPU of the service can grow, for example when entries are added but never found.
- Usually few errors: answers are correct, just expensive.

## Check
- `search_logs`: cache misses, or failed connections to Redis or Valkey.
- `get_topology`: many more calls to the service behind the cache for the same number of requests.
- `get_recent_changes`: a flag or version that changed how the cache is used.

## Fix
- A feature flag was switched on: `toggle_flag` to `off`.
- A new version: `rollback`.
- The cache server itself is down: escalate. It holds data, so restarting it is not allowed.

## Verify
- Calls behind the cache fall back to normal. A cold cache needs some minutes to fill.
