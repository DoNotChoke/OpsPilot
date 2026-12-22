# Evidence P1-08 Chaos Mesh + injector + truth

In progress: the injector and S01 (T14), S05 to S08 (T15). S02, S03, S04, S09 and S10 follow in T16.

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

## S05 to S08 under normal shop traffic
Run with `make chaos` on 2026-12-22, 20 simulated users.

| Scenario | Duration | Healthy | During the fault | After |
|---|---|---|---|---|
| S05 `currency`, image that does not exist | 30 s | 1 pod, ready | A second pod in `ImagePullBackOff`; the old pod keeps serving | 1 pod, original image |
| S06 `payment`, 50% failures | 150 s | 0% of `Charge` calls fail | 60% fail (2-minute window) | 0% |
| S07 `recommendation`, leaking cache | 10 min | Old generation 18 MB, about 8 ms per call | 122 MB after 5 minutes, up to 76 ms per call, restart after about 6 minutes | New pod, no restarts |
| S08 `ad`, 4 busy threads | 150 s | 0.003 CPU, 2 to 5 ms per call | 0.84 CPU averaged over 2 minutes (limit 1), 13 ms per call | 0.003 CPU |

- S05 fails no requests. Only pod state shows it.
- S07 is slow: nothing is visible in the first 3 minutes. It needs the 20 users; with the earlier 5 users the leak would not have shown within 10 minutes.
- Healthy traffic is about 17 payments per minute.
- Healthy noise: `EventStream` calls to flagd end with an error about every 10 minutes, when clients reconnect. No order is affected.

A flag change used to reach flagd after about a minute. With the pod annotation it takes about 1 second (measured 6 times: 0.2 to 1.2 s).

## Cleanup on kind
| Case | Result |
|---|---|
| Injector killed with `kill -9` | Fault still active; `make chaos-stop` removed it and closed the record |
| Ctrl-C during `make chaos` | Fault removed, record closed with the real end time, exit code 130 |
| Injector killed with `kill -9` during S08 | Flag stayed on; `make chaos-stop` switched it off and closed the record |
| Second injection while one is active | Refused; the running fault is not touched |

## What agents could see
- Before the policy, each network fault left an event `podnetworkchaos/payment-...` in `shop`. With `hide-chaos-events`, no new one appears. Ordinary events are still accepted.
- A `PodNetworkChaos` object stays in `shop` (limitation L4).

## Integration tests, 21 passed
```
tests/integration/test_chaos.py           6 passed in 184.14s
tests/integration/ (all other files)     15 passed in 3.56s
```
After each of S05 to S08, the flag file and all images in `shop` are compared with the state before. They are identical, and ArgoCD reports `otel-demo` as Synced.

## Resources and GitOps
- Chaos Mesh requests 224 Mi. Profile `agent` so far: 4.47 GiB of 11 GiB.
- All 10 applications are Synced/Healthy. After a hard refresh, Chaos Mesh stayed Synced with the same certificate.
