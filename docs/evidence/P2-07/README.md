# Evidence P2-07 Flink streaming

## T48: `red_metrics`
Profile `data-stream`, 2026-12-29. `uv run pytest -m integration tests/integration/test_flink.py`: 9 passed in 7:47.

### Killed in the middle
The pod of the TaskManager was deleted while it ran two jobs: the one of the shop and a probe with topics of its own.

| | |
|---|---|
| Both jobs | Back from their last checkpoint in under two minutes, without help |
| Shop: minutes around the crash | 65 (13 services, 5 minutes). All have the same requests, errors, p50, p95 and p99 as a count straight from Kafka |
| Shop: whole table | 12,349 rows, no pair of service, minute and `revision` twice. 80 minutes got a second row |
| Probe: a span before and one after the crash, same minute | First row: 1 request, p50 5 ms. Second row, `revision` 1: 2 requests, p50 25 ms. A copy of the first span did not count |

The job also came back after a restart of both pods and after OrbStack was off for five hours.

![Checkpoints in Flink's UI, restored from number 20](checkpoints.png)

Checkpoints take 0.4 s and hold 0.3 MB; 2 s and 1 MB while catching up.

### Dead letters
In the probe, a message that is not JSON and a span ten minutes late, each with its reason. From two days of the shop, about 3.1 million messages:

| Messages | |
|---|---|
| 9768 | `quote`, whose clock stops while the Mac sleeps (L9) |
| 198 | `flagd`: a call that listens for changes is one span, sent when it ends |
| 53 | Others, after pauses of the VM |

684 of them are there twice, because the job was restarted several times: this topic gets messages at least once.

### Next to Spark
Yesterday's hours that Spark has already loaded, 457 minutes per service: the number of requests is the same in 454 to 455 of them for 11 services and in 408 for `flagd`. p95 too. `quote` cannot be compared. T49 below explains the differences; one of them was a fault of this job.

### Memory and speed
| | Requested | Used |
|---|---|---|
| Profile `data-stream` | 11.04 of 12 GiB | 10.0 of 15.7 GiB in the VM, with everything else |
| JobManager | 1024 MiB | 670 MiB |
| TaskManager | 1536 MiB | 1020 MiB with one job, 1290 MiB with the probe |
| Operator | 448 MiB | 320 MiB |

Catching up: 3,500 messages per second with one core. The shop sends about 25.

### Metrics and access
`flink_jobmanager_job_numberOfCompletedCheckpoints` and `flink_taskmanager_job_task_operator_refused_messages` are in Prometheus. From another namespace port 8081 does not answer. Flink's account may not create pods or deployments, list pods or read Secrets.

## T49: Flink next to Spark
`make reconcile DAY=...`, 2026-12-30. **Off** adds the differences of all minutes without their sign, as a share of Spark's sum.

| Day | | Minutes of services | Requests off | Errors off | p99 off | Same | Late spans explain it | Unexplained |
|---|---|---|---|---|---|---|---|---|
| 2026-12-28, 02:32 to 12:28 | Shop | 7,346 | 0.61% | 0.00% | 0.26% | 6,784 | 562 | 0 |
| 2026-12-29, 04:39 to 18:35 | Shop | 5,955 | 0.50% | 0.00% | 0.26% | 5,596 | 359 | 0 |
| 2026-12-30, 05:14 to 05:50 | Shop, TaskManager killed twice, one restart with a savepoint | 479 | 0.00% | 0.00% | 0.00% | 479 | 0 | 0 |
| 2026-11-02 | Generated, with defects, sent through Kafka | 16,210 | 1.01% | 1.72% | 0.39% | 13,703 | 2,507 | 0 |

"Late" is proven for each minute: Spark counts a second time with only those spans that Kafka got at most 2 minutes after the end of the minute. If that equals Flink's numbers exactly, the late spans are the whole difference.

- **Shop:** nearly all late spans are of `quote`, whose clock stops while the Mac sleeps (L9). It is 89% and 74% off. Without it the requests of both days are 0.02% off. The rest came after pauses of the VM, such as 42 spans of `frontend` at 05:43.
- **Generated day:** the generator delivers 1% of the spans up to two hours late, on purpose. That is the 1.01%. The 3,270 spans that came twice made no difference.
- 1,670 single minutes of the generated day are more than 2% off, most by one or two spans out of few. All are in `lake.gold.red_reconciliation` with their reason; the report shows the first 20.

The cluster tests of T48 were run again with the changed job (9 passed). Two of them depended on luck and were corrected: one looked for a counter that appears only after a message was refused, one could kill the TaskManager before the first row was written.

### Generated day, by service
The TaskManager was killed twice while `red_metrics` read this day.

| Service | Minutes | Requests Flink | Requests Spark | Requests off | Errors off | p99 off | Same | Late spans | Unexplained |
|---|---|---|---|---|---|---|---|---|---|
| **all** | 16210 | 315920 | 319152 | 1.01% | 1.72% | 0.39% | 13703 | 2507 | 0 |
| ad | 1261 | 3191 | 3221 | 0.93% | 0.00% | 0.48% | 1232 | 29 | 0 |
| cart | 1423 | 19895 | 20100 | 1.02% | 0.00% | 0.40% | 1235 | 188 | 0 |
| checkout | 1093 | 2115 | 2133 | 0.84% | 3.23% | 0.32% | 1076 | 17 | 0 |
| currency | 1094 | 5886 | 5950 | 1.08% | 0.00% | 0.72% | 1033 | 61 | 0 |
| email | 1080 | 2077 | 2102 | 1.19% | - | 0.74% | 1056 | 24 | 0 |
| flagd | 1440 | 116667 | 117867 | 1.02% | - | 0.62% | 632 | 808 | 0 |
| frontend | 1440 | 74814 | 75571 | 1.00% | 1.43% | 0.47% | 869 | 571 | 0 |
| frontend-proxy | 1440 | 39011 | 39396 | 0.98% | 2.56% | 0.39% | 1108 | 332 | 0 |
| payment | 1080 | 2085 | 2102 | 0.81% | - | 0.26% | 1063 | 17 | 0 |
| product-catalog | 1440 | 40686 | 41119 | 1.05% | 0.00% | 0.27% | 1077 | 363 | 0 |
| quote | 1081 | 2081 | 2104 | 1.09% | - | 0.40% | 1058 | 23 | 0 |
| recommendation | 1257 | 3246 | 3281 | 1.07% | - | 0.32% | 1222 | 35 | 0 |
| shipping | 1081 | 4166 | 4206 | 0.95% | - | 0.51% | 1042 | 39 | 0 |

### What the comparison found
| Found | Cause | Now |
|---|---|---|
| Errors 76% off, p99 of `flagd` up to 78% | `EventStream`, a call that stays open for ten minutes and ends with an error. It came too late for Flink, but Spark counted it | It does not count as a request on either side. `fact_service_minute` was computed again for all days |
| 1 minute of `quote` missing in Flink, although its span had come in time | **A fault in `red_metrics`:** PyFlink does not save timers that were set just before a checkpoint (L19). The pods were restarted right after it | Each timer tells all minutes of its service that are due. A test with lost timers covers it. The two kills above and those in the table of 2026-12-30 lost no minute |
| 2 minutes of `flagd` with one request too many | Rows of the old job, which had counted a short `EventStream` | The two old rows were deleted. All other 12,600 minutes that both the old and the new job had written had the same number of requests |
