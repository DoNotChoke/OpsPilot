"""Do Flink and Spark say the same about a minute? If not, is it because of late spans?

Spark counts every span, Flink only those that came within two minutes of the end of their minute.
So Spark counts a second time with Flink's rule. If Flink has exactly that number, the difference is
explained; otherwise one of the two has a mistake.
"""

from datetime import UTC, date, datetime, timedelta
from functools import reduce

from pyspark.sql import Column, DataFrame, SparkSession
from pyspark.sql import functions as F

from lakehouse.spark.bronze import GENERATOR, SHOP
from lakehouse.spark.gold import red, requests
from lakehouse.spark.session import ensure, replace
from lakehouse.spark.silver import STG_SPANS

RECONCILIATION = "lake.gold.red_reconciliation"
STREAMS = {  # what `red_metrics` wrote: about the shop, or about a day that was replayed for it
    SHOP: "lake.gold.stream_service_minute",
    GENERATOR: "lake.gold.replay_stream_service_minute",
}
RULE = 120_000  # ms, `LATE` of red_metrics
KEY = ["service", "minute"]
NUMBERS = ("requests", "errors", "p50_ms", "p95_ms", "p99_ms")
KEPT = {"requests": "bigint", "errors": "bigint", "p99_ms": "double"}
SIDES = [(f"{side}_{name}", kind) for name, kind in KEPT.items() for side in ("stream", "batch")]
COLUMNS = f"""
    source string COMMENT 'generator or shop', service string, minute timestamp,
    {", ".join(f"{name} {kind}" for name, kind in SIDES)},
    late bigint COMMENT 'Spans that Flink refused because of their time',
    reason string COMMENT 'NULL if both say the same, late, or unexplained',
    day date
"""


def on_time() -> Column:
    """Flink's rule for a span, by the time at which its first copy came."""
    came = F.unix_millis("arrived")
    minute = F.unix_millis(F.date_trunc("minute", "start_time"))
    return came.between(minute - RULE, minute + 60_000 + RULE)


def _side(rows: DataFrame, name: str) -> DataFrame:
    """The numbers with the name of who found them."""
    return rows.select(*KEY, *(F.col(n).alias(f"{name}_{n}") for n in NUMBERS))


def _same(one: str, other: str) -> Column:
    """Whether two sides have the same numbers, or neither has any."""
    pairs = [(F.col(f"{one}_{n}"), F.col(f"{other}_{n}")) for n in NUMBERS]
    equal = [a.eqNullSafe(b) | F.coalesce(F.abs(a - b) < 1e-6, F.lit(False)) for a, b in pairs]
    return reduce(Column.__and__, equal)


def compared(spans: DataFrame, stream: DataFrame) -> DataFrame:
    """Each minute of each service on both sides, with the reason if they differ."""
    served = requests(spans)
    told = stream.groupBy(*KEY).agg(
        *(F.max_by(n, "requests").alias(n) for n in NUMBERS)  # of several rows the fullest counts
    )
    late = (
        served.where(~on_time())
        .groupBy("service", F.date_trunc("minute", "start_time").alias("minute"))
        .agg(F.count("*").alias("late"))
    )
    return (
        _side(told, "stream")
        .join(_side(red(served), "batch"), KEY, "full")
        .join(_side(red(served.where(on_time())), "rule"), KEY, "left")
        .join(late, KEY, "left")
        .withColumn("late", F.coalesce("late", F.lit(0)))
        .withColumn(
            "reason",
            F.when(_same("stream", "batch"), F.lit(None))
            .when(_same("stream", "rule"), "late")
            .otherwise("unexplained"),
        )
    )


def both_know(records: DataFrame, stream: DataFrame) -> tuple[datetime, datetime] | None:
    """Between which minutes both sides are complete. Flink may have missed a part of its first."""
    [told] = stream.agg(F.min("minute").alias("first"), F.max("minute").alias("last")).collect()
    [came] = records.agg(F.max("arrived").alias("last")).collect()
    if told.first is None or came.last is None:
        return None
    end = min(told.last - timedelta(minutes=2), came.last - timedelta(minutes=3))
    return (told.first + timedelta(minutes=1)).astimezone(UTC), end.astimezone(UTC)


def reconcile(spark: SparkSession, day: date) -> dict[str, int]:
    """Compare a day. Needs `stg_spans` and the table of Flink."""
    ensure(spark, RECONCILIATION, COLUMNS, "source, day")
    begin = datetime(day.year, day.month, day.day, tzinfo=UTC)
    found = {"minutes": 0, "late": 0, "unexplained": 0}
    for source, table in STREAMS.items():
        spans = spark.table(STG_SPANS).where((F.col("day") == day) & (F.col("source") == source))
        if not spark.catalog.tableExists(table) or spans.isEmpty():
            continue
        stream = spark.table(table)
        if (known := both_know(spans, stream)) is None:
            continue
        inside = F.col("minute").between(begin, begin + timedelta(days=1, minutes=-1))
        rows = (
            compared(spans, stream.where(inside))
            .where((F.col("minute") >= F.lit(known[0])) & (F.col("minute") < F.lit(known[1])))
            .select(
                F.lit(source).alias("source"),
                *KEY,
                *(name for name, _ in SIDES),
                *("late", "reason"),
                F.lit(day).alias("day"),
            )
        )
        ordered = rows.coalesce(1).sortWithinPartitions(*KEY)
        replace(ordered, RECONCILIATION, source=source, day=str(day))
        mine = (F.col("source") == source) & (F.col("day") == day)
        for reason, count in (
            spark.table(RECONCILIATION).where(mine).groupBy("reason").count().collect()
        ):
            found["minutes"] += count
            if reason:
                found[reason] += count
    return found
