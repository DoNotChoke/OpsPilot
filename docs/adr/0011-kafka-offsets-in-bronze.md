# 0011 — The bronze tables know how far Kafka was read

- **Status:** Accepted
- **Date:** 2026-12-28

## Context
Spark brings the messages of the shop from Kafka to bronze. It must go on where the last run ended, and lose or repeat nothing if a run dies. The plan of Phase 2 wanted a stream with `availableNow`, which stops when it has caught up and keeps its position in a checkpoint, a folder in S3.

`make down PROFILE=data` deletes Kafka's volume, and the next Kafka starts at offset 0 with a new cluster id. A checkpoint would then point to messages that do not exist, or, worse, to others.

## Decision
A batch job reads each topic from the last offset in the table to the newest in Kafka. Each row of bronze keeps its `offset`, and in `origin` the cluster id, topic and partition.

## Consequences
- Messages and position are written in one commit of Iceberg. There is no second place that can disagree.
- A new Kafka cluster is read from its beginning, without anybody deleting a checkpoint.
- The table itself shows if something is missing: the offsets of a partition have no gaps. Each run reports the sum of the gaps as `missing`.
- Two runs at the same time would both write the same messages. `make spark` allows one pod at a time, and Airflow must do the same. Silver would remove the copies.
- A run reads everything new at once. That is fine for the 1.5 days that Kafka keeps here (30 s). For EKS, `minPartitions` can spread it.

## Alternatives considered
1. **`availableNow` with a checkpoint:** also exactly once, but the checkpoint has to be deleted by hand for each new cluster.
2. **Offsets in a consumer group:** written apart from the data, so a crash in between loses or repeats messages.
