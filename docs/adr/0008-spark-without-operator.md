# 0008 — A Spark job is one pod, started by Airflow, without the Spark operator

- **Status:** Accepted
- **Date:** 2026-12-25

## Context
P0-02 pinned the Spark operator. Locally there are at most 10 GB of data and about 2.5 GiB of memory left for a job. The newest Spark is 4.3, but Iceberg 1.12.0 has a runtime only up to Spark 4.1.

## Decision
- A job is **one pod** that runs `spark-submit --master local[4]`. Airflow starts it with its Kubernetes pod operator; `make spark` does the same by hand.
- **Spark 4.1.4 with Iceberg 1.12.0**, in our own image, so that a job downloads nothing.
- On EKS the same command gets `--master k8s://...` and executors. Jobs must not depend on the master: no local paths, no `collect` of large data.

## Consequences
- No operator, no webhook, and no separate executor pods locally.
- Shuffles stay inside one JVM. Skew is still visible in the times and sizes of tasks, but there is no network cost to measure before the EKS day.
- Moving to Spark 4.3 waits for Iceberg.
- Measured in T43: a pod needs 3 GiB, 1.5 of them heap. With 2.5 GiB it was killed while removing duplicates.

## Alternatives considered
1. **Spark operator:** `SparkApplication` objects are nice to look at, but cost an extra controller and at least two pods per job.
2. **Spark Connect server:** always on, so it takes memory while nothing runs.
