"""Bronze: messages as they came, with where and when. Nothing is corrected here."""

from datetime import date

from pyspark.sql import DataFrame, SparkSession
from pyspark.sql import functions as F

from lakehouse.spark.session import LANDING, replace

RAW_SPANS = "lake.bronze.raw_spans"
GENERATOR = "generator"  # the other source will be `shop`, from Kafka


def create(spark: SparkSession) -> None:
    """The table, if it is not there yet."""
    spark.sql("CREATE NAMESPACE IF NOT EXISTS lake.bronze")
    spark.sql(f"""
        CREATE TABLE IF NOT EXISTS {RAW_SPANS} (
            message string COMMENT 'One OTLP message in JSON, as in the topic otel.spans',
            source string COMMENT 'generator or shop',
            origin string COMMENT 'File it came from',
            arrived timestamp COMMENT 'Hour in which it arrived; its spans can be older',
            day date COMMENT 'Day of arrival',
            ingested_at timestamp COMMENT 'When the job ran; the only value that a rerun changes'
        ) USING iceberg PARTITIONED BY (source, day)
        TBLPROPERTIES ('write.distribution-mode' = 'none')
    """)


def messages(spark: SparkSession, topic: str, day: date, landing: str = LANDING) -> DataFrame:
    """The files that arrived on a day, one row per line."""
    lines = spark.read.text(f"{landing}/{topic}/day={day}")
    origin = F.regexp_extract("_metadata.file_path", rf"({topic}/day=.*)$", 1)
    hour = F.regexp_extract("origin", r"/hour=(\d\d)", 1)
    return lines.select(F.col("value").alias("message"), origin.alias("origin")).select(
        "message",
        F.lit(GENERATOR).alias("source"),
        "origin",
        F.to_timestamp(F.concat(F.lit(f"{day} "), hour, F.lit(":00:00"))).alias("arrived"),
        F.lit(day).alias("day"),
        F.current_timestamp().alias("ingested_at"),
    )


def raw_spans(spark: SparkSession, day: date, landing: str = LANDING) -> dict[str, int]:
    """Load the spans that arrived on a day."""
    create(spark)
    replace(messages(spark, "otel.spans", day, landing), RAW_SPANS, source=GENERATOR, day=str(day))
    rows = spark.table(RAW_SPANS).where((F.col("source") == GENERATOR) & (F.col("day") == day))
    return {"messages": rows.count()}
