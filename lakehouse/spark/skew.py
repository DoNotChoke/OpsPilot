"""How much one very active user slows a join, and what helps. Started by scripts/skew.py.

For every request: how many did the same user make in the minute before? One user makes 20% of the
requests, and a join by user puts all of them into one partition. Unless one side is below 10 MB:
then Spark hands it to every task (broadcast) and there are no partitions by user.
"""

import base64
import gzip
import json
import os
import sys
import time
from pathlib import Path
from typing import NamedTuple

from pyspark.sql import DataFrame, SparkSession
from pyspark.sql import functions as F

from lakehouse.spark.session import cluster, start
from lakehouse.spark.silver import STG_SPANS

EVENTS = Path("/tmp/events")
RUNS = 3
OF_USER = ["user"]
OF_MINUTE = ["user", "minute"]
LARGE = {"spark.sql.autoBroadcastJoinThreshold": "-1"}  # as if both sides were above 10 MB
# Spark splits a partition from 256 MB and 5 times the median on. It looks at compressed bytes, and
# 20% of the rows with the same user compress well: 3 times the rows are only 1.8 times the bytes.
SPLIT = {
    **LARGE,
    "spark.sql.adaptive.skewJoin.skewedPartitionThresholdInBytes": "256KB",
    "spark.sql.adaptive.skewJoin.skewedPartitionFactor": "1.5",
    "spark.sql.adaptive.advisoryPartitionSizeInBytes": "256KB",
}


class Way(NamedTuple):
    """One way to run the join."""

    keys: list[str]
    settings: dict[str, str]


WAYS = {
    "broadcast": Way(OF_USER, {}),  # what the jobs do with so few rows
    "before": Way(OF_USER, LARGE),
    "split": Way(OF_USER, SPLIT),
    "minute": Way(OF_MINUTE, LARGE),
}


def requests(spark: SparkSession, first: str, last: str) -> DataFrame:
    """Calls that reached a service and name their user."""
    user = F.coalesce(F.col("attributes")["user.id"], F.col("attributes")["session.id"])
    return (
        spark.table(STG_SPANS)
        .where(F.col("day").between(first, last) & (F.col("kind") == "server"))
        .select("span_id", user.alias("user"), F.col("start_time").alias("time"))
        .where("user <> ''")
    )


def recent(calls: DataFrame, keys: list[str]) -> DataFrame:
    """Per request the number by the same user in the last minute, with itself.

    With the minute as a second key the requests of one user spread over many partitions. A
    request then also has to be found from the minute after its own.
    """
    minute = F.floor(F.unix_seconds("time") / 60)
    earlier = calls.select(
        "user",
        F.col("time").alias("earlier"),
        F.explode(F.sequence(minute, minute + 1) if keys == OF_MINUTE else F.array(minute)).alias(
            "minute"
        ),
    )
    pairs = calls.withColumn("minute", minute).join(earlier, keys)
    near = pairs.where("earlier <= time AND earlier > time - INTERVAL 1 MINUTE")
    return near.groupBy("span_id").agg(F.count("*").alias("requests"))


def measure(way: Way, first: str, last: str, **log: str) -> dict[str, object]:
    """Seconds of each run, without the time to read the table."""
    spark = start({**cluster(os.environ), **way.settings, **log})
    calls = requests(spark, first, last).cache()
    rows, seconds = calls.count(), []
    for _ in range(RUNS):
        begin = time.monotonic()
        recent(calls, way.keys).write.format("noop").mode("overwrite").save()
        seconds.append(round(time.monotonic() - begin, 2))
    spark.stop()
    return {"requests": rows, "seconds": seconds}


def main() -> None:
    """Each way in a session of its own. Prints the times and the event logs of Spark."""
    first, last = sys.argv[1:]
    for name, way in WAYS.items():
        folder = EVENTS / name
        folder.mkdir(parents=True)
        log = {
            "spark.eventLog.enabled": "true",
            "spark.eventLog.rolling.enabled": "false",
            "spark.eventLog.compress": "false",  # done below, with gzip
            "spark.eventLog.dir": folder.as_uri(),
        }
        found = measure(way, first, last, **log)
        [events] = folder.iterdir()
        text = base64.b64encode(gzip.compress(events.read_bytes(), mtime=0)).decode()
        print(json.dumps({"way": name, **found, "events": text}), flush=True)


if __name__ == "__main__":
    main()
