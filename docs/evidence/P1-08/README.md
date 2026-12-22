# Evidence P1-08 Chaos Mesh + injector + truth

In progress: S01 and the injector (T14). The other nine scenarios follow in T15 and T16.

## S01 under normal shop traffic
```
$ make chaos SCENARIO=S01 DURATION=2m
inj-0004: S01 is active for 120s
done; truth is in data/truth/fault_injections.jsonl
```
Truth record:
```json
{"injection_id": "inj-0004", "scenario_id": "S01", "incident_hint": null, "target_service": "payment", "fault_type": "latency", "t_start": "2026-12-22T09:02:13Z", "t_end": "2026-12-22T09:04:13Z", "expected_action_kinds": ["none", "escalate"], "params": {"delay_ms": 800}}
```
Seconds per `checkout` → `payment` call, `rate(...[1m])`. The metrics arrive later than the fault: Tempo and the 1-minute window add up to a minute.

| UTC | Phase | Mean seen by `checkout` | Mean of `payment`'s own spans |
|---|---|---|---|
| 09:02:30 | before (in the metrics) | 0.004 | 0.001 |
| 09:03:00 | during | 0.809 | 0.002 |
| 09:03:30 | during | 0.805 | 0.001 |
| 09:04:00 | during | 0.803 | 0.000 |
| 09:04:30 | during | 0.804 | 0.000 |
| 09:05:00 | after | 0.009 | 0.005 |
| 09:05:30 | after | 0.005 | 0.002 |

- The delay is invisible in `payment`'s own spans. Tools and alerts need the caller's view.
- p99 from the histogram moves from 0.099 to 1.592. Both are interpolated inside wide buckets (one covers 0.8 to 1.6 s), so the mean is the better proof.

## Cleanup on kind
| Case | Result |
|---|---|
| Injector killed with `kill -9` | Fault still active; `make chaos-stop` removed it and closed the record |
| Ctrl-C during `make chaos` | Fault removed, record closed with the real end time, exit code 130 |
| Second injection while one is active | Refused; the running fault is not touched |

## What agents could see
- Before the policy, each network fault left an event `podnetworkchaos/payment-...` in `shop`. With `hide-chaos-events`, no new one appears. Ordinary events are still accepted.
- A `PodNetworkChaos` object stays in `shop` (limitation L4).

## Integration tests, 17 passed
```
tests/integration/test_chaos.py           2 passed in 77.98s
tests/integration/ (all other files)     15 passed in 23.39s
```

## Resources and GitOps
- Chaos Mesh requests 224 Mi. Profile `agent` so far: 4.47 GiB of 11 GiB.
- All 10 applications are Synced/Healthy. After a hard refresh, Chaos Mesh stayed Synced with the same certificate.
