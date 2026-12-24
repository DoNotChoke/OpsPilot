# High error rate

A service answers, but a large share of its answers are errors.

## Symptoms
- `error_ratio` jumps, while pods are ready and do not restart.
- Services further up report errors as well. The first cause is usually the service furthest down.

## Check
- `get_topology`: follow the edges with errors down to the last service that has them.
- `get_trace_exemplars`: which call fails first, and with which message?
- `search_logs`: exceptions or refused requests in that service.
- `get_recent_changes`: what was switched, configured or deployed just before?

## Fix
- A feature flag was switched on: `toggle_flag` to `off`.
- A new version: `rollback`.
- The errors come from a service it calls: fix that one, not this one.
- No change and no clear message: escalate.

## Verify
- `error_ratio` is back to 0 at the service and at its callers.
