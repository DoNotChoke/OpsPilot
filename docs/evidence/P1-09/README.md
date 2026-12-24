# Evidence P1-09 Alert rules + alert-bridge

T31, the alert rules. T32 adds `alert-bridge`.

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
