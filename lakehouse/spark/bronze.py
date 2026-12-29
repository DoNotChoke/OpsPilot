"""Bronze: messages as they came, with where and when. Nothing is corrected here."""

import json
from datetime import date
from typing import Any

from pyspark.sql import DataFrame, SparkSession, Window
from pyspark.sql import functions as F

from lakehouse.spark.session import LANDING, ensure, replace

GENERATOR, SHOP = "generator", "shop"  # made up, or from Kafka
RAW = {  # table of each topic
    "otel.spans": "lake.bronze.raw_spans",
    "otel.logs": "lake.bronze.raw_logs",
    "otel.metrics": "lake.bronze.raw_metrics",
    "k8s.events": "lake.bronze.raw_k8s_events",
    "change.events": "lake.bronze.raw_changes",
}
COLUMNS = """
    message string COMMENT 'As it came, JSON',
    source string COMMENT 'generator or shop',
    origin string COMMENT 'File, or kafka/<cluster>/<topic>/<partition>',
    offset bigint COMMENT 'Position in the partition; for files it only gives the order',
    arrived timestamp COMMENT 'When it came; for files see bronze.files',
    day date COMMENT 'Day of arrival',
    ingested_at timestamp COMMENT 'When the job ran'
"""


def files(spark: SparkSession, topic: str, day: date, landing: str = LANDING) -> DataFrame:
    """The files of the generator that arrived on a day, one row per line.

    Lines are in the order in which they arrive. So one came when the newest span before it began,
    or a few seconds later. Of spans from the hour before (`from-`) only the hour is known; the end
    of it is taken, so that nobody uses them too early. Other signals are never late.
    """
    lines = spark.read.text(f"{landing}/{topic}/day={day}")
    origin = F.regexp_extract("_metadata.file_path", rf"({topic}/day=.*)$", 1)
    hour = F.regexp_extract("origin", r"/hour=(\d\d)", 1)
    first = F.regexp_extract("message", r'imeUnixNano": ?"(\d+)"', 1).try_cast("bigint")
    before = Window.partitionBy("origin").orderBy("offset")
    whole = F.to_timestamp(F.concat(F.lit(f"{day} "), hour, F.lit(":00:00")))
    late = F.col("origin").contains(".from-")
    newest = F.timestamp_micros(F.expr("newest DIV 1000"))
    found = lines.select(
        F.col("value").alias("message"),
        origin.alias("origin"),
        F.monotonically_increasing_id().alias("offset"),
    ).withColumn("newest", F.max(first).over(before))
    return found.select(
        "message",
        F.lit(GENERATOR).alias("source"),
        "origin",
        "offset",
        F.when(late, whole + F.expr("INTERVAL 1 HOUR"))
        .otherwise(
            F.greatest(whole, F.least(F.coalesce(newest, whole), whole + F.expr("INTERVAL 1 HOUR")))
        )
        .alias("arrived"),
        F.lit(day).alias("day"),
        F.current_timestamp().alias("ingested_at"),
    )


def raw(spark: SparkSession, day: date, topic: str, landing: str = LANDING) -> dict[str, int]:
    """Load the files of a topic that arrived on a day."""
    table = RAW[topic]
    ensure(spark, table, COLUMNS, "source, day")
    replace(files(spark, topic, day, landing), table, source=GENERATOR, day=str(day))
    rows = spark.table(table).where((F.col("source") == GENERATOR) & (F.col("day") == day))
    return {"messages": rows.count()}


def records(kafka: DataFrame, cluster: str) -> DataFrame:
    """Rows of Spark's Kafka reader in the columns of bronze."""
    return kafka.select(
        F.col("value").cast("string").alias("message"),
        F.lit(SHOP).alias("source"),
        F.concat_ws("/", F.lit("kafka"), F.lit(cluster), "topic", "partition").alias("origin"),
        "offset",
        F.col("timestamp").alias("arrived"),
        F.to_date("timestamp").alias("day"),
        F.current_timestamp().alias("ingested_at"),
    )


def _cluster(spark: SparkSession, servers: str) -> tuple[str, dict[str, int]]:
    """Id of the Kafka cluster, and how many partitions each topic has."""
    java: Any = spark._jvm
    settings = java.java.util.Properties()
    settings.put("bootstrap.servers", servers)
    admin = java.org.apache.kafka.clients.admin.AdminClient.create(settings)
    try:
        topics = admin.describeTopics(java.java.util.ArrayList(list(RAW))).allTopicNames().get()
        counts = {name: topics.get(name).partitions().size() for name in RAW}
        return str(admin.describeCluster().clusterId().get()), counts
    finally:
        admin.close()


def stored(spark: SparkSession, topic: str, cluster: str) -> dict[int, tuple[int, int]]:
    """Per partition: the last offset in the table, and how many before it are missing."""
    here = f"kafka/{cluster}/{topic}/"
    rows = (
        spark.table(RAW[topic])
        .where((F.col("source") == SHOP) & F.col("origin").startswith(here))
        .groupBy("origin")
        .agg(F.min("offset").alias("first"), F.max("offset").alias("last"), F.count("*").alias("n"))
    ).collect()
    return {
        int(row.origin.removeprefix(here)): (row.last, row.last - row.first + 1 - row.n)
        for row in rows
    }


def starts(partitions: int, last: dict[int, tuple[int, int]]) -> dict[str, int]:
    """Where to go on in each partition: after the last one stored, or at the oldest (-2)."""
    return {str(p): last[p][0] + 1 if p in last else -2 for p in range(partitions)}


def raw_shop(spark: SparkSession, servers: str) -> dict[str, int]:
    """Read every topic from where the last run ended up to now.

    How far it got is read from the table itself. So messages and position are written in one step,
    and a run that dies in between loses and repeats nothing.
    """
    cluster, partitions = _cluster(spark, servers)
    found = {"missing": 0}
    for topic, table in RAW.items():
        ensure(spark, table, COLUMNS, "source, day")
        kafka = (
            spark.read.format("kafka")
            .option("kafka.bootstrap.servers", servers)
            .option("subscribe", topic)
            .option(
                "startingOffsets",
                json.dumps({topic: starts(partitions[topic], stored(spark, topic, cluster))}),
            )
            .option("failOnDataLoss", "false")  # what Kafka deleted is gone; `missing` tells
        )
        before = spark.table(table).where(F.col("source") == SHOP).count()
        rows = records(kafka.load(), cluster)
        # several days at once, and files that are small enough to be read side by side
        options = {"fanout-enabled": "true", "target-file-size-bytes": str(32 * 1024**2)}
        rows.writeTo(table).options(**options).append()
        found[topic] = spark.table(table).where(F.col("source") == SHOP).count() - before
        found["missing"] += sum(gap for _, gap in stored(spark, topic, cluster).values())
    return found
