# 0012 — Flink jobs in Python, on one cluster, with Kafka's time as the clock

- **Status:** Accepted. Drain3 is not used after all (ADR 0013); the reasons for Python stay
- **Date:** 2026-12-29

## Context
P2-07 needs three jobs that compute features while the data arrives. They must give the same numbers as Spark (T49, T50), survive a crash, and fit into `data-stream` next to Debezium. The rest of the project is Python, and `log_templates` needs Drain3, a Python library.

## Decision
- **PyFlink.** The DataStream API for state and timers, tables for Kafka and Iceberg. PyFlink has no wheel for Linux on arm64, so the image builds it from source.
- **One session cluster for all jobs**, in the namespace `lakehouse`, since only pods there reach the catalog. One TaskManager with one slot per job.
- **`mode: standalone`.** The operator makes the pods. In Flink's native mode Flink starts them itself, and its account could then start a pod that mounts any Secret of the namespace, also the key of the truth. Now the account can only write ConfigMaps, and Flink's S3 key opens `lake` and `flink`, not `truth`.
- **Kafka's time decides what is late.** A span counts if Kafka got it at most 2 minutes after the end of its minute. That depends on the message alone, so a job that reads the messages again finds the same numbers, however fast it reads. A rule by watermark would give other numbers after each crash.
- **Rows are totals and are only added.** A minute that gets more spans gets a second row. Of several rows for a minute, the one with the most requests counts.

## Consequences
- The table gets each row exactly once, with the checkpoint that contains it. A row is visible up to a minute after it was computed; the topic has it at once.
- The topic can get a message twice after a crash. Consumers take the newest one of a minute.
- If the cluster is deleted, its checkpoints are forgotten. The jobs then start with the oldest message in Kafka and write minutes again; the rule above picks the complete row.
- Python costs memory: each job has its own Python process in the TaskManager.
- The operator itself can read the Secrets of `lakehouse`, as its chart demands. It runs no code of ours.

## Alternatives considered
1. **Jobs in Java or SQL:** faster and smaller, but the project would get a second language, and Drain3 would have to be replaced.
2. **One cluster per job (application mode):** better isolation, but a JobManager of 1 GiB for each job. Meant for EKS.
3. **Iceberg upserts instead of added rows:** one row per minute, but with delete files in every checkpoint, which every reader has to apply until they are compacted.
