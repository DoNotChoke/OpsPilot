"""Gold: numbers that answer questions, small enough to query by hand."""

from datetime import date

from pyspark.sql import DataFrame, SparkSession
from pyspark.sql import functions as F

from lakehouse.spark.session import ensure, real_requests, replace
from lakehouse.spark.silver import STG_CHANGES, STG_SPANS
from services.common.requests import OPEN_CALL

FACT_SERVICE_MINUTE = "lake.gold.fact_service_minute"
FACT_DEPLOYMENT = "lake.gold.fact_deployment"
COLUMNS = """
    service string, minute timestamp,
    requests bigint COMMENT 'Calls that reached it; those of generator are divided by its scale',
    errors bigint COMMENT 'Those that it answered with an error',
    p50_ms double, p95_ms double, p99_ms double,
    source string COMMENT 'generator or shop',
    day date
"""
DEPLOYMENTS = """
    service string, time timestamp, kind string COMMENT 'deploy, config or scale',
    detail string COMMENT 'What changed',
    old_version string COMMENT 'Tag of the image; NULL if it stayed the same',
    new_version string COMMENT 'Same',
    source string COMMENT 'generator or shop', day date
"""


def requests(spans: DataFrame) -> DataFrame:
    """The calls that a service answered, without connections that stay open."""
    return spans.where(F.col("kind") == "server").where(~F.col("name").endswith(OPEN_CALL))


def red(spans: DataFrame) -> DataFrame:
    """Requests, errors and duration per service and minute, as they are in the spans."""
    exact = F.expr("percentile(duration_ms, array(0.5D, 0.95D, 0.99D))")
    return (
        requests(spans)
        .groupBy("service", F.date_trunc("minute", "start_time").alias("minute"), "source")
        .agg(
            F.count("*").alias("requests"),
            F.count_if(F.col("status") == "error").alias("errors"),
            exact.alias("exact"),
        )
        .select(
            *("source", "service", "minute", "requests", "errors"),
            *(F.col("exact")[n].alias(f"p{share}_ms") for n, share in enumerate((50, 95, 99))),
        )
    )


def service_minutes(spans: DataFrame) -> DataFrame:
    """The same as the real shop would have it. A minute without requests is absent."""
    return red(spans).select(
        *("service", "minute"),
        *(real_requests(name).alias(name) for name in ("requests", "errors")),
        *("p50_ms", "p95_ms", "p99_ms", "source"),
        F.to_date("minute").alias("day"),
    )


def fact_service_minute(spark: SparkSession, day: date) -> dict[str, int]:
    """The minutes of a day."""
    ensure(spark, FACT_SERVICE_MINUTE, COLUMNS, "day")
    rows = service_minutes(spark.table(STG_SPANS).where(F.col("day") == day))
    replace(
        rows.coalesce(1).sortWithinPartitions("service", "minute"),
        FACT_SERVICE_MINUTE,
        day=str(day),
    )
    [found] = (
        spark.table(FACT_SERVICE_MINUTE)
        .where(F.col("day") == day)
        .agg(F.count("*").alias("rows"), F.coalesce(F.sum("requests"), F.lit(0)).alias("requests"))
        .collect()
    )
    return {"rows": found.rows, "requests": found.requests}


def deployments(changes: DataFrame) -> DataFrame:
    """Changes that replace the pods of a service. The target of a flag is no service."""
    tag = "nullif(regexp_extract(detail, '^image .+:([^ ]+) -> .+:([^ ]+)$', {}), '')"
    return changes.where("kind IN ('deploy', 'config', 'scale')").selectExpr(
        *("target AS service", "time", "kind", "detail"),
        *(f"{tag.format(n)} AS {name}_version" for n, name in ((1, "old"), (2, "new"))),
        *("source", "day"),
    )


def fact_deployment(spark: SparkSession, day: date) -> dict[str, int]:
    """The deployments of a day."""
    ensure(spark, FACT_DEPLOYMENT, DEPLOYMENTS, "day")
    rows = deployments(spark.table(STG_CHANGES).where(F.col("day") == day))
    replace(rows.coalesce(1).sortWithinPartitions("time"), FACT_DEPLOYMENT, day=str(day))
    return {"rows": spark.table(FACT_DEPLOYMENT).where(F.col("day") == day).count()}
