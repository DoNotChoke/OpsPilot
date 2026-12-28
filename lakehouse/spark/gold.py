"""Gold: numbers that answer questions, small enough to query by hand."""

from datetime import date

from pyspark.sql import DataFrame, SparkSession
from pyspark.sql import functions as F

from lakehouse.spark.session import replace
from lakehouse.spark.silver import STG_SPANS

FACT_SERVICE_MINUTE = "lake.gold.fact_service_minute"


def create(spark: SparkSession) -> None:
    """The table, if it is not there yet."""
    spark.sql("CREATE NAMESPACE IF NOT EXISTS lake.gold")
    spark.sql(f"""
        CREATE TABLE IF NOT EXISTS {FACT_SERVICE_MINUTE} (
            service string, minute timestamp,
            requests bigint COMMENT 'Calls that reached the service, seen by itself',
            errors bigint COMMENT 'Those that it answered with an error',
            p50_ms double, p95_ms double, p99_ms double,
            source string COMMENT 'generator or shop; the first makes 10% of the requests',
            day date
        ) USING iceberg PARTITIONED BY (day)
        TBLPROPERTIES ('write.distribution-mode' = 'none')
    """)


def service_minutes(spans: DataFrame) -> DataFrame:
    """Requests, errors and duration per service and minute. A minute without requests is absent."""
    exact = F.expr("percentile(duration_ms, array(0.5D, 0.95D, 0.99D))")
    return (
        spans.where("kind = 'server'")
        .groupBy("service", F.date_trunc("minute", "start_time").alias("minute"), "source")
        .agg(
            F.count("*").alias("requests"),
            F.count_if(F.col("status") == "error").alias("errors"),
            exact.alias("exact"),
        )
        .select(
            *("service", "minute", "requests", "errors"),
            *(F.col("exact")[n].alias(f"p{share}_ms") for n, share in enumerate((50, 95, 99))),
            "source",
            F.to_date("minute").alias("day"),
        )
    )


def fact_service_minute(spark: SparkSession, day: date) -> dict[str, int]:
    """The minutes of a day."""
    create(spark)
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
