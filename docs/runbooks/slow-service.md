# Slow service

A service takes longer for its own work. Its answers are correct but late.

## Symptoms
- `server_p99_ms` is high, not only `p99_ms`.
- Services that call it become slow too, up to the user.
- Few or no errors, until callers reach their timeouts.

## Check
- `get_trace_exemplars` with `only_errors` false: which step takes the time? If it waits for another service or a database, continue there.
- `cpu_saturation` near 1: see CPU saturation.
- `get_recent_changes`: a new version, setting or flag.

## Fix
- Undo the change that made it slow: `rollback`, or `toggle_flag` to `off`.
- Slow under more load than usual: `scale`.
- Slow without a cause that you can name: escalate with an example trace.

## Verify
- p99 of the service and of its callers is back to normal.
