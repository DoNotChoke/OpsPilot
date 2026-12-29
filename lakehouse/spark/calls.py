"""Who calls whom: one row per call, and from these the edges between services."""

from datetime import UTC, date, datetime, timedelta

from pyspark.sql import DataFrame, SparkSession
from pyspark.sql import functions as F

from lakehouse.spark.session import ensure, real_requests, replace
from lakehouse.spark.silver import STG_SPANS

STG_CALLS = "lake.silver.stg_calls"
SERVICE_DEPENDENCY_EDGE = "lake.gold.service_dependency_edge"
CALLS = """
    trace_id string, span_id string COMMENT 'The span of the caller',
    caller string, service string COMMENT 'Who was called, also if the call never arrived',
    time timestamp COMMENT 'Start, by the clock of the caller',
    duration_ms double COMMENT 'What the caller waited',
    failed boolean COMMENT 'Either side reports an error',
    arrived boolean COMMENT 'The called service has a span of it; databases have none',
    source string COMMENT 'generator or shop', day date,
    known_at timestamp COMMENT 'When the caller had its answer and its span was there',
    known_failed boolean COMMENT 'Like failed, but only with what was there at known_at'
"""
EDGES = """
    caller string, service string COMMENT 'Who was called', minute timestamp,
    requests bigint COMMENT 'Those of generator are divided by its scale, as in the real shop',
    errors bigint COMMENT 'Same',
    p50_ms double COMMENT 'What the caller waited', p95_ms double, p99_ms double,
    source string COMMENT 'generator or shop', day date
"""
LATE = "INTERVAL 2 MINUTES"  # what comes later than this after its end counts nowhere below
LATER = timedelta(hours=1)  # a call around midnight can reach the other service on the next day


def _named(attribute: str) -> str:
    """SQL for the text of an attribute of the caller's span."""
    return f"try_element_at(attributes, '{attribute}')"


# How a caller names the other side, best first: Envoy, gRPC, an address that is a name, HTTP.
TARGET = f"""coalesce(
    {_named("upstream_cluster.name")},
    lower(regexp_replace(regexp_extract({_named("rpc.service")}, '^oteldemo\\\\.(.+)Service$', 1),
        '(?<=[a-z])(?=[A-Z])', '-')),
    {_named("server.address")},
    parse_url({_named("http.url")}, 'HOST')
)"""


def known_at(start: str, duration_ms: str) -> str:
    """SQL for the time from which a span or call can be used: it is over, and it was there."""
    return f"greatest(arrived, {start} + make_dt_interval(0, 0, 0, {duration_ms} / 1000))"


def as_known(found: DataFrame) -> DataFrame:
    """Calls as a watcher sees them live: at the time they become known, without late ones."""
    end = "time + make_dt_interval(0, 0, 0, duration_ms / 1000)"
    return found.where(f"known_at <= {end} + {LATE}").withColumns(
        {"time": F.col("known_at"), "failed": F.col("known_failed")}
    )


def calls(spans: DataFrame) -> DataFrame:
    """One row per span of a caller whose other side is known, from it or from the caller."""
    arrived = (
        spans.where("kind IN ('server', 'consumer') AND parent_span_id IS NOT NULL")
        .groupBy("trace_id", F.col("parent_span_id").alias("span_id"))
        .agg(
            F.min("service").alias("called"),
            F.max(F.expr("status = 'error'")).alias("broken"),
            F.max("arrived").alias("came"),
        )
    )
    asked = spans.where("kind IN ('client', 'producer')").withColumn("target", F.expr(TARGET))
    is_name = "target RLIKE '[a-z]' AND target <> 'localhost'"
    return (
        asked.withColumn("known_at", F.expr(known_at("start_time", "duration_ms")))
        .join(arrived, ["trace_id", "span_id"], "left")
        .withColumn("target", F.expr(f"coalesce(called, if({is_name}, target, NULL))"))
        .where("target IS NOT NULL AND target <> service")
        .selectExpr(
            *("trace_id", "span_id", "service AS caller", "target AS service"),
            *("start_time AS time", "duration_ms"),
            "status = 'error' OR coalesce(broken, false) AS failed",
            "called IS NOT NULL AS arrived",
            *("source", "to_date(start_time) AS day", "known_at"),
            "status = 'error' OR coalesce(broken AND came <= known_at, false) AS known_failed",
        )
    )


def stg_calls(spark: SparkSession, day: date) -> dict[str, int]:
    """The calls that began on a day."""
    ensure(spark, STG_CALLS, CALLS, "day")
    begin = datetime(day.year, day.month, day.day, tzinfo=UTC)
    spans = spark.table(STG_SPANS).where(
        F.col("day").between(day, day + timedelta(days=1))
        & (F.col("start_time") < begin + timedelta(days=1) + LATER)
    )
    found = calls(spans).where(F.col("day") == day)
    replace(found.coalesce(4).sortWithinPartitions("service", "time"), STG_CALLS, day=str(day))
    return {"rows": spark.table(STG_CALLS).where(F.col("day") == day).count()}


def edges(found: DataFrame) -> DataFrame:
    """Rate, errors and waiting time per caller, called service and minute."""
    exact = F.expr("percentile(duration_ms, array(0.5D, 0.95D, 0.99D))")
    return (
        found.groupBy("caller", "service", F.date_trunc("minute", "time").alias("minute"), "source")
        .agg(
            F.count("*").alias("requests"),
            F.count_if("failed").alias("errors"),
            exact.alias("exact"),
        )
        .select(
            *("caller", "service", "minute"),
            *(real_requests(name).alias(name) for name in ("requests", "errors")),
            *(F.col("exact")[n].alias(f"p{share}_ms") for n, share in enumerate((50, 95, 99))),
            "source",
            F.to_date("minute").alias("day"),
        )
    )


def service_dependency_edge(spark: SparkSession, day: date) -> dict[str, int]:
    """The edges of a day, minute by minute."""
    ensure(spark, SERVICE_DEPENDENCY_EDGE, EDGES, "day")
    rows = edges(spark.table(STG_CALLS).where(F.col("day") == day))
    ordered = rows.coalesce(1).sortWithinPartitions("caller", "service", "minute")
    replace(ordered, SERVICE_DEPENDENCY_EDGE, day=str(day))
    here = spark.table(SERVICE_DEPENDENCY_EDGE).where(F.col("day") == day)
    return {"rows": here.count(), "edges": here.select("caller", "service").distinct().count()}
