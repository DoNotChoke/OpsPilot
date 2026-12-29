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
Yesterday's hours that Spark has already loaded, 457 minutes per service: the number of requests is the same in 454 to 455 of them for 11 services and in 408 for `flagd`. p95 too. `quote` cannot be compared. T49 explains the differences.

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
