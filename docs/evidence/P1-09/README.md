# Evidence P1-09 Alert rules + alert-bridge

The first part is T31, the alert rules. The second is T32, `alert-bridge`.

## Quiet shop
2026-12-24, 04:40 to 05:11 UTC, 20 simulated users, no fault. `count_over_time(ALERTS[31m])`, firing and pending:
```
["Watchdog","firing",null,"62"]
```
How close normal load came to a limit in that time:

| Signal | Worst value | Limit |
|---|---|---|
| Failed requests | none | 5% |
| p99 seen by callers | 99 ms (`checkout`) | 200 ms |
| Requests compared with usual | 65% (`currency`) | 40% |
| Memory of the limit | 84% (`flagd`, its usual value) | 95% |

## Time to the first alert
Same day, 05:11 to 06:10 UTC. Each fault ran for 3.5 minutes (S07: 10 minutes) through `make chaos`, after all alerts of the one before had ended. Seconds count from `t_start` in the truth to the moment the alert is firing in Prometheus. One run each, read every 3 s; evaluation every 30 s makes about 30 s of difference between runs.

| Scenario | Target | First alert | After | First alert on the target | Alerts in total |
|---|---|---|---|---|---|
| S01 | `payment` | `ShopRequestsSlow` | 66 s | same | 4 |
| S02 | `product-catalog` | `ShopContainerRestarted` | 42 s | same | 13 |
| S03 | `checkout` | `ShopContainerRestarted` | 37 s | same | 8 |
| S04 | `recommendation` | `ShopCpuSaturated` | 120 s | same | 1 |
| S05 | `currency` | `ShopPodsUnavailable` | 114 s | same | 1 |
| S06 | `payment` | `ShopRequestErrors` | 120 s | same | 2 |
| S07 | `recommendation` | `ShopContainerRestarted` | **447 s, missed** | same | 2 |
| S08 | `ad` | `ShopCpuSaturated` | 150 s | same | 1 |
| S09 | `payment` | `ShopRequestsSlow` on `frontend` | 87 s | `ShopRequestsMissing`, 148 s | 6 |
| S10 | `shipping` | `ShopRequestErrors` | 67 s | same | 9 |

Nine of ten are within 3 minutes. An alert is counted once per service.

After these runs `ShopMemorySaturated` went from 1 minute to 30 s, because S07 was over before it could fire. The two slowest scenarios were then repeated, 06:12 to 06:31 UTC:

| Scenario | First alert | After |
|---|---|---|
| S08 | `ShopCpuSaturated` | 125 s and 149 s |
| S07 | `ShopContainerRestarted` | **357 s, missed** |

The 30 quiet minutes were not repeated for this change: the condition was not true at any moment of them, so a shorter wait would not have fired either.

## S07 cannot be seen within 3 minutes
Memory of the `recommendation` container during S07, as a share of its limit:

| Seconds | 0 | 180 | 300 | 360 | 390 | 420 | 450 |
|---|---|---|---|---|---|---|---|
| Memory | 36% | 36% | 37% | 39% | 81% | 90% | 29%, restarted |

The leak grows inside heap that the JVM already holds, so the container looks normal for six minutes and is killed within about a minute.

In the second run the container filled up twice. `ShopMemorySaturated` missed the first time and caught the second (598 s): memory is high for only one or two samples, so this alert is a matter of luck in S07. `ShopContainerRestarted` came in both runs.

## For T32
- One fault gives up to 13 alerts on up to 11 services. For S02 and S03 the last one comes 120 s and 151 s after the first, longer than a grouping window of 2 minutes.
- Alerts stay for up to 160 s after the fault, because the rates look back 2 minutes and restarts 3 minutes.

## Tests
`promtool test rules` through `tests/test_alert_rules.py`: 18 tests, one for each symptom and each kind of normal noise, among them the `EventStream` errors of flagd, a restart of Tempo and a service that always uses 85% of its memory. 18 changes to the rules were tried by hand; the tests catch 17. The last one, a longer window in half of the restart rule, changes nothing in the result.

# alert-bridge (T32)

## The grouping rule on real alerts
All alerts of 2026-12-24, as Prometheus recorded them, went through `group` in `services/alert_bridge/grouping.py`, for each injected fault alone. Two alerts belong together if one service calls the other and they are at most 2 minutes apart.

| Faults | Incidents for each |
|---|---|
| 43 with alerts, of S01 to S10 | 1 |
| 1 without alerts (S06 for 62 s) | 0 |

Allowing one service in between gave nothing better, so the stricter rule was taken.

## S06: one incident, one session
`tests/integration/test_incident.py` with the real agents on 2026-12-24, 17:30 to 17:43 UTC. Nobody wrote to the commander; the alerts started it. The bridge's pod was killed twice in each run: while it collected alerts, and when the task existed.
```
inj-0001: S06 is active for 1800s
Incident: inc-20261224-0004
Severity: SEV2, because a part of the requests fails
Cause: payment service, error_rate, confidence: 0.9
Action: toggle the paymentFailure flag off, applied
Recovered: yes
Postmortem: file:///data/postmortems/inc-20261224-0004.md
.inj-0001: S06 is active for 1800s
Incident: inc-20261224-0005
Severity: SEV2, because error ratios are high for checkout and payment
Cause: payment service error rate due to the paymentFailure feature flag being toggled on, causing invalid token errors
Action: Remediation was rejected by a person
Recovered: not checked
Postmortem: file:///data/postmortems/inc-20261224-0005.md
.
2 passed, 2 deselected in 760.80s (0:12:40)
```
Each test checks that there is exactly one new incident, and that the only new session in the list of the kagent UI is the one of this incident.

![The session of inc-20261224-0005 in the kagent UI](session.png)

## S03: ten alerts, one incident
S03 is the scenario whose alerts are spread most. `make chaos SCENARIO=S03 DURATION=4m`, 17:53:38 UTC:

| Time | What |
|---|---|
| 17:54:09 | First alert: `ShopContainerRestarted` on `checkout` |
| 17:54:14 | `inc-20261224-0006` opened |
| 17:55:01 | Given to the commander, 83 s after the start of the fault |
| 17:55:09 | `ShopPodsUnavailable` on `checkout` |
| 17:56:09 | Eight more alerts, on 8 services. All joined; no second incident |

## What only the cluster showed
- **`ALERT_BRIDGE_PORT`.** Kubernetes sets such a variable for every Service, and here it is also a setting. The pod crashed until `enableServiceLinks: false`.
- **kagent answers with an error for a context without a session**, not with an empty list. The lookup before sending would have failed forever.
- **An alert that was already over opened a second incident.** The bridge had been down while it fired, and Prometheus repeats ended alerts for a while. Such alerts are now ignored if they ended more than 2 minutes ago.
- **Two faults close together become one incident.** S03 was first injected while the alerts of an S06 were still firing. Its alerts joined `inc-20261224-0005`, and the commander was not started again (L15).
- **The model can propose again after a rejection** (L16). Once `remediation-agent` asked for the same change a second time. Nothing was changed.

## A crash at the worst moment
`tests/integration/test_alert_bridge.py`, with real Postgres and kagent and the stub agent, in 2 s: the process dies after kagent got the task and before the store knows it. The next process finds the task by its context id, and kagent has exactly one task with the incident's text.

## All tests
2026-12-25, 02:16 to 03:01 UTC, on a new RTX 4090: 651 unit and 198 integration tests. Two integration tests failed at first and passed when run again:
- `test_every_service_has_span_metrics`: the Mac had slept, so `quote` sent no metrics (L9). A new pod fixed it.
- `test_an_approved_fix_ends_the_incident`: there was one incident as expected, but `rca-agent` copied its id wrongly, `inc-20261225-000002` for `inc-20261225-0002` (L13). The test also began while alerts of the scenario before still came; it now waits until none fired for 2.5 minutes. The next run, `inc-20261225-0004`, was approved, applied and recovered.

`rca-agent` was right in 10 of 10 tries.
