"""Silver: one row per span, with columns that have a meaning, and every span only once."""

from datetime import UTC, date, datetime, timedelta

from pyspark.sql import DataFrame, SparkSession, Window
from pyspark.sql import functions as F

from lakehouse.spark.bronze import RAW_SPANS
from lakehouse.spark.session import replace

STG_SPANS = "lake.silver.stg_spans"
# How long before and after a day its spans can arrive: a clock can be wrong by seconds, and late
# spans come in the next hour at the latest (docs/generator.md).
MARGIN = timedelta(hours=2)
KINDS = ("unspecified", "internal", "server", "client", "producer", "consumer")  # by OTLP number
STATUS = ("unset", "ok", "error")

# A value is an object with one entry, for example {"intValue": "200"}. As a map it needs no list
# of all types, and lists stay JSON text.
ATTRIBUTES = "attributes: ARRAY<STRUCT<key: STRING, value: MAP<STRING, STRING>>>"
SPAN = f"""STRUCT<traceId: STRING, spanId: STRING, parentSpanId: STRING, name: STRING, kind: INT,
    startTimeUnixNano: STRING, endTimeUnixNano: STRING,
    status: STRUCT<code: INT, message: STRING>, {ATTRIBUTES}>"""
MESSAGE = f"""resourceSpans ARRAY<STRUCT<
    resource: STRUCT<{ATTRIBUTES}>,
    scopeSpans: ARRAY<STRUCT<spans: ARRAY<{SPAN}>>>>>"""


def create(spark: SparkSession) -> None:
    """The table, if it is not there yet."""
    spark.sql("CREATE NAMESPACE IF NOT EXISTS lake.silver")
    spark.sql(f"""
        CREATE TABLE IF NOT EXISTS {STG_SPANS} (
            trace_id string, span_id string, parent_span_id string COMMENT 'NULL: the first span',
            service string, service_version string, name string,
            kind string COMMENT 'server: the service was called; client: it called another one',
            start_time timestamp, duration_ms double,
            status string COMMENT 'unset, ok or error', status_message string,
            attributes map<string, string>,
            source string COMMENT 'generator or shop',
            origin string COMMENT 'File of the first copy',
            arrived timestamp COMMENT 'Hour in which the first copy arrived',
            copies bigint COMMENT 'How often it arrived; more than 1 means duplicates were removed',
            day date COMMENT 'Day of start_time'
        ) USING iceberg PARTITIONED BY (day)
        TBLPROPERTIES ('write.distribution-mode' = 'none')
    """)


def named(attributes: str) -> str:
    """SQL that turns a list of attributes into a map from key to text."""
    entry = "struct(a.key, try_element_at(map_values(a.value), 1))"
    return f"map_from_entries(transform(coalesce({attributes}, array()), a -> {entry}))"


def choice(number: str, names: tuple[str, ...]) -> str:
    """SQL for the name that belongs to a number; 0 is left out in JSON."""
    listed = ", ".join(f"'{name}'" for name in names)
    return f"try_element_at(array({listed}), coalesce({number}, 0) + 1)"


def spans(messages: DataFrame) -> DataFrame:
    """One row per span in the messages. A message that is not OTLP stops the job."""
    # T44 sends such messages to a table of their own instead
    failure = "raise_error(concat('not a message with spans: ', origin))"
    parsed = messages.withColumn("parsed", F.from_json("message", MESSAGE)).withColumn(
        "parts", F.expr(f"if(size(parsed.resourceSpans) > 0, parsed.resourceSpans, {failure})")
    )
    services = parsed.select("source", "origin", "arrived", F.explode("parts").alias("part"))
    scopes = services.select(
        *("source", "origin", "arrived"),
        F.expr(named("part.resource.attributes")).alias("resource"),
        F.explode("part.scopeSpans").alias("scope"),
    )
    rows = scopes.select("*", F.explode("scope.spans").alias("span"))
    start, end = "CAST(span.startTimeUnixNano AS BIGINT)", "CAST(span.endTimeUnixNano AS BIGINT)"
    return rows.selectExpr(
        "span.traceId AS trace_id",
        "span.spanId AS span_id",
        "nullif(span.parentSpanId, '') AS parent_span_id",
        "resource['service.name'] AS service",
        "resource['service.version'] AS service_version",
        "span.name AS name",
        f"{choice('span.kind', KINDS)} AS kind",
        f"timestamp_micros({start} DIV 1000) AS start_time",
        f"({end} - {start}) / 1e6D AS duration_ms",
        f"{choice('span.status.code', STATUS)} AS status",
        "nullif(span.status.message, '') AS status_message",
        f"{named('span.attributes')} AS attributes",
        *("source", "origin", "arrived"),
    )


def once(rows: DataFrame) -> DataFrame:
    """Each span once: the copy that came first, and how many there were."""
    same = Window.partitionBy("trace_id", "span_id")
    first = same.orderBy("arrived", "origin")
    return (
        rows.withColumn("copies", F.count("*").over(same))
        .withColumn("copy", F.row_number().over(first))
        .where("copy = 1")
        .drop("copy")
    )


def stg_spans(spark: SparkSession, day: date) -> dict[str, int]:
    """All spans that began on a day. Load the day after it first, or the latest are missing."""
    create(spark)
    begin = datetime(day.year, day.month, day.day, tzinfo=UTC)
    raw = spark.table(RAW_SPANS).where(
        F.col("day").between(day - timedelta(days=1), day + timedelta(days=1))
        & (F.col("arrived") >= begin - MARGIN)
        & (F.col("arrived") < begin + timedelta(days=1) + MARGIN)
    )
    rows = spans(raw).withColumn("day", F.to_date("start_time")).where(F.col("day") == day)
    replace(once(rows).sortWithinPartitions("service", "start_time"), STG_SPANS, day=str(day))
    [found] = (
        spark.table(STG_SPANS)
        .where(F.col("day") == day)
        .agg(F.count("*").alias("spans"), F.coalesce(F.sum("copies"), F.lit(0)).alias("copies"))
        .collect()
    )
    return {"spans": found.spans, "duplicates_removed": found.copies - found.spans}
