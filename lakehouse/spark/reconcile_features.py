"""Do `log_templates` and `change_cep` of Flink find what the features of Spark say?

Two things are compared, each with a short text for both sides: how often a service wrote a template
in a minute and whether that was the first time, and when trouble began after a change.
"""

from datetime import UTC, date, datetime, timedelta

from pyspark.sql import DataFrame, SparkSession
from pyspark.sql import functions as F

from lakehouse.spark.bronze import GENERATOR, SHOP
from lakehouse.spark.features import FEAT_SERVICE_WINDOW, live
from lakehouse.spark.reconcile import both_know
from lakehouse.spark.session import ensure, replace
from lakehouse.spark.silver import STG_LOGS

RECONCILIATION = "lake.gold.feature_reconciliation"
PREFIX = {SHOP: "lake.gold.", GENERATOR: "lake.gold.replay_"}  # what was replayed has own tables
COLUMNS = """
    source string COMMENT 'generator or shop',
    feature string COMMENT 'template or change', service string,
    at timestamp COMMENT 'The minute of a template, or the time of a change',
    name string COMMENT 'Id of the template',
    stream string COMMENT 'What Flink says, NULL: nothing', batch string COMMENT 'What Spark says',
    reason string COMMENT 'NULL if both say the same, or unexplained', day date
"""
KEY = ["service", "at", "name"]
SAID = "concat(records, if(first, ' new', ''))"
SOON = timedelta(minutes=12)  # so long after a change it is not yet clear whether trouble follows
TROUBLE = "coalesce(concat('trouble at ', date_format(trouble_at, 'HH:mm')), 'no trouble')"


def templates(logs: DataFrame, stream: DataFrame) -> DataFrame:
    """Each template of each minute. Spark also begins where Flink did, or less would be new."""
    [begin] = stream.agg(F.min("minute").alias("minute")).collect()
    known = live(logs.where("template_id IS NOT NULL AND service IS NOT NULL")).where(
        F.col("minute") >= F.lit(begin.minute)
    )
    first = known.groupBy("service", "template_id").agg(F.min("minute").alias("first_minute"))
    batch = (
        known.groupBy("service", "minute", "template_id")
        .agg(F.count("*").alias("records"))
        .join(first, ["service", "template_id"])
        .withColumn("first", F.col("minute") == F.col("first_minute"))
    )
    # A job without a state tells some minutes again. Then the row with the most counts.
    told = stream.groupBy("service", "minute", "template_id").agg(
        F.max("records").alias("records"), F.max(F.col("first_at").isNotNull()).alias("first")
    )
    names = {"minute": "at", "template_id": "name"}
    return _both(
        told.withColumnsRenamed(names).selectExpr(*KEY, f"{SAID} AS stream"),
        batch.withColumnsRenamed(names).selectExpr(*KEY, f"{SAID} AS batch"),
    )


def changes(windows: DataFrame, stream: DataFrame, end: datetime) -> DataFrame:
    """Each change with the time at which trouble began, if it did before the end of the day."""
    ago = "make_dt_interval(0, 0, 0, minutes_since_change * 60)"
    batch = (
        windows.where("minutes_since_change IS NOT NULL")
        .withColumn("at", F.expr(f"date_trunc('second', moment - {ago} + INTERVAL 1 MILLISECOND)"))
        .groupBy("service", "at")
        .agg(F.expr("min(moment) FILTER (WHERE trouble_after_change)").alias("trouble_at"))
    )
    told = (
        stream.withColumn("at", F.date_trunc("second", "changed_at"))
        .groupBy("service", "at")
        .agg(F.min(F.when(F.col("trouble_at") < end, F.col("trouble_at"))).alias("trouble_at"))
    )
    return _both(
        told.selectExpr("service", "at", "'' AS name", f"{TROUBLE} AS stream"),
        batch.selectExpr("service", "at", "'' AS name", f"{TROUBLE} AS batch"),
    )


def _both(stream: DataFrame, batch: DataFrame) -> DataFrame:
    """Side by side, with the reason if they differ."""
    same = F.col("stream").eqNullSafe(F.col("batch"))
    reason = F.when(same, F.lit(None)).otherwise("unexplained")
    return stream.join(batch, KEY, "full").withColumn("reason", reason)


def reconcile_features(spark: SparkSession, day: date) -> dict[str, int]:
    """Compare a day. Needs `stg_logs` and `feat_service_window` and the tables of Flink."""
    ensure(spark, RECONCILIATION, COLUMNS, "source, day")
    begin = datetime(day.year, day.month, day.day, tzinfo=UTC)
    end = begin + timedelta(days=1)
    found = {"template": 0, "change": 0, "unexplained": 0}
    for source, prefix in PREFIX.items():
        if not spark.catalog.tableExists(f"{prefix}stream_template_minute"):
            continue
        told = spark.table(f"{prefix}stream_template_minute")
        logs = spark.table(STG_LOGS).where(
            (F.col("source") == source) & (F.col("day") <= day + timedelta(days=1))
        )
        windows = spark.table(FEAT_SERVICE_WINDOW).where(
            (F.col("day") == day) & (F.col("source") == source)
        )
        if (known := both_know(logs, told)) is None or windows.isEmpty():
            continue
        since, until = max(known[0], begin), min(known[1], end)
        changed = changes(windows, spark.table(f"{prefix}stream_change"), end)
        parts = {
            "template": templates(logs, told).where(F.col("at") < until),
            "change": changed.where(F.col("at") < min(known[1] - SOON, end)),
        }
        rows = [
            part.where(F.col("at") >= since).select(
                F.lit(source).alias("source"),
                F.lit(name).alias("feature"),
                *(*KEY, "stream", "batch", "reason"),
                F.lit(day).alias("day"),
            )
            for name, part in parts.items()
        ]
        ordered = rows[0].union(rows[1]).coalesce(1).sortWithinPartitions("feature", *KEY)
        replace(ordered, RECONCILIATION, source=source, day=str(day))
        mine = (F.col("source") == source) & (F.col("day") == day)
        for row in spark.table(RECONCILIATION).where(mine).collect():
            found[row.feature] += 1
            found["unexplained"] += row.reason is not None
    return found
