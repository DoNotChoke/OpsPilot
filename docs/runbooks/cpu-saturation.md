# CPU saturation

A service uses all the CPU it may have. The kernel then slows it down (throttling).

## Symptoms
- `cpu_saturation` close to 1.
- `server_p99_ms` rises together with `p99_ms`: the service itself is slower.
- Usually no errors at first; timeouts at the callers come later.

## Check
- Has `rate` gone up as well? Then it is load. If not, the same requests need more work than before.
- `get_recent_changes`: a new version or a feature flag that adds work.

## Fix
- A feature flag was switched on shortly before: `toggle_flag` to `off`.
- A new version came shortly before: `rollback`.
- More load, or no known cause: `scale` to more replicas to share the work.

## Verify
- `cpu_saturation` is clearly below 0.9 and latency is back to normal.
