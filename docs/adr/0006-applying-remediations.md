# 0006 — How a proposal is applied and verified

- **Status:** Accepted
- **Date:** 2026-12-24

## Context
`apply_remediation` is the only call that changes the shop. A person approves it in kagent, but kagent does not guard the server behind it: any gateway client or pod could call the tool, an approval can arrive late (L5), and a call can be repeated. After the change, someone must say whether it helped. PROJECT §6.2 gives `verify_slo(service, wait="3m")`.

## Decision
**Who may apply**
- The gateway lets only the client `remediation-agent` use `apply_remediation`. The rule lists the tools that others may use, so a new tool is closed until someone opens it.
- A NetworkPolicy lets only the gateway and Prometheus reach the server, so nothing goes around the gateway.

**What is applied**
- Exactly the patch that was dry-run. It fails if the target has changed since.
- A proposal works once. It is marked as used before the patch is sent. If the server stops in between, the change is lost and not repeated.

**What recovered means**
- All pods run the current version, and for 60 seconds the metrics of the last minute stay within fixed limits: errors 5 %, p99 500 ms, no restarts, no unready pods, CPU 90 % and memory 95 % of the limit, traffic at least 30 % of the usual.
- The limits are fixed, not compared with the hour before, because a fault that lasts would become normal. Only traffic needs a comparison: the median of three hours.
- 60 seconds, because metrics arrive 20 to 40 seconds late. With 30 seconds, S06 was called recovered right after it had started: the calm was from before.
- The default wait is 5 minutes, not 3. A flag needs up to a minute to arrive, metrics cover the last minute, and callers of a replaced pod can hang for 135 seconds.

**What is remembered**
- Each call writes a JSON log line, which is the audit log, and a row in Postgres, which is the timeline. `verify_slo` gets an `incident_id` for that.

## Consequences
- After an unclear failure, such as a timeout, the agent must look at the state and propose again.
- The limits fit the light traffic of the demo. With about 15 requests per minute, a single error is above 5 %, so `verify_slo` then waits another minute.
- Prometheus could technically call the tools. It is not controlled by agents.
- `kubectl port-forward` goes around the NetworkPolicy. It needs admin access to the cluster.

## Alternatives considered
- **A key check in the server:** a second place for keys, next to the gateway.
- **Marking the proposal after the patch:** a crash in between would allow the same change twice.
- **`verify_slo` returns at once and the agent calls it again:** costs the model a turn each time, and small models give up or loop.
