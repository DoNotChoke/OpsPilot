# Faulty feature flag

A feature flag turns on code that does not work, or not under real load. No new version is deployed.

## Symptoms
- Errors, latency or CPU use change from one minute to the next, at the time a flag changed.
- Images, settings and number of replicas are the same as before.

## Check
- `get_recent_changes`: entries of kind `flag`. They are listed for every service, because a flag does not say whom it affects. The name often does.
- Compare the time of the flag with the start of the problem.

## Fix
- `toggle_flag` to `off` for that flag. Other flags stay as they are.
- `rollback` and `restart` do not change flags.

## Verify
- It can take a minute until all services have the new value, and longer until the metrics show it.
