# Crash loop

A container ends soon after its start, again and again. Kubernetes waits longer before each new start (`CrashLoopBackOff`).

## Symptoms
- `restarts` goes up, and pods switch between ready and unready.
- Callers see short bursts of errors or refused connections, with calm in between.
- The process exits with a code other than 0, or a failing liveness probe kills it.

## Check
- `search_logs`: the last lines before the exit. A stack trace or a missing setting names the cause.
- `get_recent_changes`: a new version or setting shortly before points to a bad deploy.
- Memory close to its limit before each restart points to out of memory instead.

## Fix
- After a change: `rollback`.
- Without a change: `restart` once, which also ends the waiting time between starts. If the container fails again, the cause is still there: escalate with the last log lines.

## Verify
- No restarts for several minutes. A back-off can last up to five.
