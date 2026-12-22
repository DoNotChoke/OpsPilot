# Evidence P1-08 Chaos Mesh + injector + truth

All ten scenarios run on kind through `make chaos`; none needed a replacement.

## All ten scenarios under normal shop traffic
2026-12-22, 10:33 to 11:22 UTC, 20 simulated users, 2 minutes each (S07: 10 minutes), one after the other. A healthy shop has 12 to 19 orders per minute and none fail.

| Scenario | Target | Orders per minute | What is visible | Orders normal again | Screenshot |
|---|---|---|---|---|---|
| S01 | `payment` | 22 ok, 0 failed | `checkout` waits 0.83 s per payment call, normally 4 ms | < 1 min | [S01](S01.png) |
| S02 | `product-catalog` | 5 ok, 10 failed | Container keeps restarting and is not ready. Side effect: `recommendation` uses 0.5 CPU | < 1 min | [S02](S02.png) |
| S03 | `checkout` | 0 ok, 14 failed | `OOMKilled`, restarts, not ready | < 1 min | [S03](S03.png) |
| S04 | `recommendation` | 16 ok, 0 failed | CPU at its limit of 1 core; 28 ms per call, normally 6 ms | < 1 min | [S04](S04.png) |
| S05 | `currency` | 21 ok, 0 failed | A second pod is not ready, `ImagePullBackOff` | < 1 min | [S05](S05.png) |
| S06 | `payment` | 5 ok, 7 failed | About half of the payments fail | < 1 min | [S06](S06.png) |
| S07 | `recommendation` | 14 ok, 0 failed | JVM old generation grows from 18 to 129 MB, then one restart. Ran 10 minutes | < 1 min | [S07](S07.png) |
| S08 | `ad` | 11 ok, 0 failed | CPU at its limit of 1 core; 15 ms per call, normally 1 ms | < 1 min | [S08](S08.png) |
| S09 | `payment` | 0 ok, 0 failed | Orders hang, up to 214 s, so both counts drop to zero | 97 s | [S09](S09.png) |
| S10 | `shipping` | 1 ok, 13 failed | `shipping` cannot resolve `quote` | < 1 min | [S10](S10.png) |

Orders are the frontend's `PlaceOrder` calls. The screenshots show the Grafana dashboard "Shop impact" from 90 s before to 150 s after each fault. Rates are 2-minute averages, so curves rise and fall late, and the edges can show the scenario before or after.

What this means for alerts and evals:
- **S09 raises no errors.** Traffic disappears instead. After the fault is removed, open connections wait for the next TCP retry, which took 97 s here and can take up to 2 minutes. A run that starts earlier sees leftovers of S09.
- **S02 has a second symptom.** The gRPC client of `recommendation` keeps a thread busy while `product-catalog` is down. It looks like S04 but is not the cause.
- **S05 fails no requests.** Only pod state shows it.
- **S06 is not an error on the frontend's own request span.** Count its `PlaceOrder` calls, or the errors of `payment`.
- S10 was run twice, because the first run started while S09 was still recovering. The table has the second run.

## S01 in detail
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

## S05 to S08, first runs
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

## ArgoCD no longer reverts faults
With `selfHeal: false`, ArgoCD still synced once for each new commit. After a push that did not touch the shop, a manual change was reverted within one second (10:18:07 and 10:23:22 UTC). Any fault of kind `flag` or `image` would have vanished the same way, with a wrong truth record. Now the shop has no automated sync:

| Case | Result |
|---|---|
| Change the shop, new commit, refresh | Change stays, `otel-demo` is `OutOfSync` |
| `make up PROFILE=agent` afterwards | Shop is back to git, `Synced` |

## Integration tests
Before T16:
```
tests/integration/test_chaos.py           6 passed in 184.14s
tests/integration/ (all other files)     15 passed in 3.56s
```
With T16, `test_chaos.py` has 11 tests, all passed (S04 after its precondition learned to wait for the after-effect of S02). After each fault, no event in `shop` mentions chaos, and no chaos object is left.

After each of S05 to S08, the flag file and all images in `shop` are compared with the state before. They are identical, and ArgoCD reports `otel-demo` as Synced.

## Resources and GitOps
- Chaos Mesh requests 224 Mi. Profile `agent` so far: 4.47 GiB of 11 GiB.
- All 10 applications are Synced/Healthy. After a hard refresh, Chaos Mesh stayed Synced with the same certificate.
