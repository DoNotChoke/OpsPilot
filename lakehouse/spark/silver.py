"""Silver: one row per span, log, metric value, event or change, in columns that have a meaning.

Real and generated messages take the same way through here. Each thing is there only once, and a
message that breaks its contract goes to `dead_letters` instead.
"""

from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import NamedTuple

from pyspark.sql import DataFrame, Observation, SparkSession, Window
from pyspark.sql import functions as F

from lakehouse.spark.bronze import RAW
from lakehouse.spark.contract import problem_in
from lakehouse.spark.session import ensure, replace
from services.common.templates import template_id

STG_SPANS = "lake.silver.stg_spans"
STG_LOGS = "lake.silver.stg_logs"
STG_METRICS = "lake.silver.stg_metrics"
STG_EVENTS = "lake.silver.stg_k8s_events"
STG_CHANGES = "lake.silver.stg_changes"
DEAD_LETTERS = "lake.bronze.dead_letters"

# How long before and after a day its records can arrive: a clock can be wrong by seconds, and late
# spans come in the next hour at the latest (docs/generator.md).
MARGIN = timedelta(hours=2)
SMOKE = "opspilot-smoke"  # what `make kafka-smoke` sends
KINDS = ("unspecified", "internal", "server", "client", "producer", "consumer")  # by OTLP number
STATUS = ("unset", "ok", "error")
LEVELS = ("trace", "debug", "info", "warn", "error", "fatal")  # four OTLP numbers each
WORDS = {"noti": "info", "erro": "error", "err": "error", "crit": "fatal", "pani": "fatal"} | {
    level[:4]: level for level in LEVELS
}
UNITS = {  # to seconds, bytes and shares
    "ms": ("s", 1e-3),
    "us": ("s", 1e-6),
    "ns": ("s", 1e-9),
    "KiBy": ("By", 1024),
    "MiBy": ("By", 1024**2),
    "%": ("1", 0.01),
}
# Kubernetes puts such letters after the name of a Deployment, and more after that for each pod.
LETTERS = "[bcdfghjklmnpqrstvwxz2456789]"
SUFFIX = f"-{LETTERS}{{6,10}}(-{LETTERS}{{5}})?$"

# A value is an object with one entry, for example {"intValue": "200"}. As a map it needs no list
# of all types, and lists stay JSON text.
ATTRIBUTES = "attributes: ARRAY<STRUCT<key: STRING, value: MAP<STRING, STRING>>>"
SPAN = f"""STRUCT<traceId: STRING, spanId: STRING, parentSpanId: STRING, name: STRING, kind: INT,
    startTimeUnixNano: STRING, endTimeUnixNano: STRING,
    status: STRUCT<code: INT, message: STRING>, {ATTRIBUTES}>"""
SPANS = f"""resourceSpans ARRAY<STRUCT<
    resource: STRUCT<{ATTRIBUTES}>,
    scopeSpans: ARRAY<STRUCT<spans: ARRAY<{SPAN}>>>>>"""


def logs_of(body: str) -> str:
    """The schema of a message with log records, whose text or object is in `body`."""
    record = f"""STRUCT<timeUnixNano: STRING, observedTimeUnixNano: STRING, severityNumber: INT,
        severityText: STRING, body: {body}, traceId: STRING, spanId: STRING, {ATTRIBUTES}>"""
    return f"""resourceLogs ARRAY<STRUCT<
        resource: STRUCT<{ATTRIBUTES}>,
        scopeLogs: ARRAY<STRUCT<scope: STRUCT<name: STRING>, logRecords: ARRAY<{record}>>>>>"""


def fields_of(value: str) -> str:
    """The type of an OTLP object: a list of keys and values. Other values are left out."""
    return f"""STRUCT<stringValue: STRING, intValue: STRING,
        kvlistValue: STRUCT<values: ARRAY<STRUCT<key: STRING, value: {value}>>>>"""


POINTS = f"""dataPoints: ARRAY<STRUCT<
    timeUnixNano: STRING, asInt: STRING, asDouble: DOUBLE, {ATTRIBUTES}>>"""
METRICS = f"""resourceMetrics ARRAY<STRUCT<
    resource: STRUCT<{ATTRIBUTES}>,
    scopeMetrics: ARRAY<STRUCT<metrics: ARRAY<STRUCT<name: STRING, unit: STRING,
        gauge: STRUCT<{POINTS}>, sum: STRUCT<{POINTS}, isMonotonic: BOOLEAN>>>>>>>"""
EVENTS = logs_of(fields_of(fields_of(fields_of("STRUCT<stringValue: STRING>"))))
CHANGE = "ts STRING, kind STRING, target STRING, detail STRING"

CAME = ("source", "origin", "arrived")
ALWAYS = """
    source string COMMENT 'generator or shop',
    origin string COMMENT 'File or partition of the first copy',
    arrived timestamp COMMENT 'When the first copy came; for files only the hour',
    copies bigint COMMENT 'How often it came; more than 1 means duplicates were removed',
    day date COMMENT 'Day of its own time, not of arrival'
"""


def named(attributes: str) -> str:
    """SQL that turns a list of attributes into a map from key to text."""
    entry = "struct(a.key, try_element_at(map_values(a.value), 1))"
    return f"map_from_entries(transform(coalesce({attributes}, array()), a -> {entry}))"


def field(values: str, key: str) -> str:
    """SQL for one value in an OTLP object."""
    return f"try_element_at(filter({values}, v -> v.key = '{key}'), 1).value"


def choice(number: str, names: tuple[str, ...]) -> str:
    """SQL for the name that belongs to a number; 0 is left out in JSON."""
    listed = ", ".join(f"'{name}'" for name in names)
    return f"try_element_at(array({listed}), CAST(coalesce({number}, 0) AS INT) + 1)"


def moment(nanoseconds: str) -> str:
    """SQL for the time that OTLP writes as text."""
    return f"timestamp_micros(CAST({nanoseconds} AS BIGINT) DIV 1000)"


def owner(name: str) -> str:
    """SQL for the Deployment that a pod or ReplicaSet belongs to. In the shop that is a service."""
    return f"regexp_replace({name}, '{SUFFIX}', '')"


def once(rows: DataFrame, *key: str) -> DataFrame:
    """Each thing once: the copy that came first, and how many there were."""
    same = Window.partitionBy(*key)
    first = same.orderBy("arrived", "origin", *(["offset"] if "offset" in rows.columns else []))
    return (
        rows.withColumn("copies", F.count("*").over(same))
        .withColumn("copy", F.row_number().over(first))
        .where("copy = 1")
        .drop("copy")
    )


def once_sent(messages: DataFrame) -> DataFrame:
    """Each message once. For what has no id: the collector sends again when no answer came."""
    marked = messages.withColumn("content", F.sha2("message", 256))
    return once(marked, "source", "content").drop("content")


def _records(messages: DataFrame, schema: str, parts: str, scopes: str, *keep: str) -> DataFrame:
    """One row per scope in OTLP messages, with the attributes of the resource."""
    parsed = messages.select(*CAME, *keep, F.from_json("message", schema).alias("parsed"))
    services = parsed.select(*CAME, *keep, F.explode(f"parsed.{parts}").alias("part"))
    return services.select(
        *(*CAME, *keep),
        F.expr(named("part.resource.attributes")).alias("resource"),
        F.explode(f"part.{scopes}").alias("scope"),
    )


def spans(messages: DataFrame) -> DataFrame:
    """One row per span."""
    rows = _records(messages, SPANS, "resourceSpans", "scopeSpans").select(
        *CAME, "resource", F.explode("scope.spans").alias("span")
    )
    start, end = "CAST(span.startTimeUnixNano AS BIGINT)", "CAST(span.endTimeUnixNano AS BIGINT)"
    found = rows.selectExpr(
        "span.traceId AS trace_id",
        "span.spanId AS span_id",
        "nullif(span.parentSpanId, '') AS parent_span_id",
        "resource['service.name'] AS service",
        "resource['service.version'] AS service_version",
        "span.name AS name",
        f"{choice('span.kind', KINDS)} AS kind",
        f"{moment('span.startTimeUnixNano')} AS start_time",
        f"({end} - {start}) / 1e6D AS duration_ms",
        f"{choice('span.status.code', STATUS)} AS status",
        "nullif(span.status.message, '') AS status_message",
        f"{named('span.attributes')} AS attributes",
        *CAME,
    )
    return once(found, "trace_id", "span_id")


def logs(messages: DataFrame) -> DataFrame:
    """One row per log record, from plain text and from JSON text alike."""
    scopes = _records(
        once_sent(messages),
        logs_of("MAP<STRING, STRING>"),
        *("resourceLogs", "scopeLogs", "copies"),
    )
    rows = scopes.select(
        *(*CAME, "copies", "resource", F.col("scope.scope.name").alias("scope_name")),
        F.explode("scope.logRecords").alias("log"),
    )
    text = "try_element_at(map_values(log.body), 1)"
    inside = "from_json(text, 'message STRING, level STRING, logger STRING')"
    words = ", ".join(f"'{word}', '{level}'" for word, level in WORDS.items())
    level = "lower(coalesce(nullif(log.severityText, ''), inside.level))"
    by_number = choice("(log.severityNumber + 3) DIV 4 - 1", LEVELS)
    template = F.udf(lambda message: None if message is None else template_id(message), "string")
    return (
        rows.withColumn("text", F.expr(text))
        .withColumn("inside", F.expr(f"if(text LIKE '{{%', {inside}, NULL)"))
        .withColumn("message", F.expr("coalesce(inside.message, text)"))
        .selectExpr(
            "resource['service.name'] AS service",
            "resource['service.version'] AS service_version",
            f"{moment('coalesce(log.timeUnixNano, log.observedTimeUnixNano)')} AS time",
            f"""coalesce(if(log.severityNumber > 0, {by_number}, NULL),
                try_element_at(map({words}), substr({level}, 1, 4)), 'unknown') AS level""",
            "message",
            "coalesce(inside.logger, nullif(scope_name, '')) AS logger",
            "nullif(log.traceId, '') AS trace_id",
            "nullif(log.spanId, '') AS span_id",
            f"{named('log.attributes')} AS attributes",
            *(*CAME, "copies"),
        )
        .withColumn("template_id", template("message"))
    )


def metrics(messages: DataFrame) -> DataFrame:
    """One row per value of a gauge or sum. Histograms are left out: durations are in the spans."""
    scopes = _records(once_sent(messages), METRICS, "resourceMetrics", "scopeMetrics", "copies")
    each = scopes.select(
        *(*CAME, "copies", "resource"), F.explode("scope.metrics").alias("metric")
    ).select(
        "*", F.expr("explode(coalesce(metric.gauge.dataPoints, metric.sum.dataPoints)) AS point")
    )
    pod = "coalesce(resource['k8s.pod.name'], resource['host.name'])"
    kubernetes = "coalesce(resource['k8s.pod.name'], resource['k8s.replicaset.name'])"
    units = ", ".join(f"'{unit}', struct('{to}', {by}D)" for unit, (to, by) in UNITS.items())
    return (
        each.withColumn("base", F.expr(f"try_element_at(map({units}), metric.unit)"))
        .selectExpr(
            f"""coalesce(resource['service.name'], resource['k8s.container.name'],
                resource['k8s.deployment.name'], {owner(kubernetes)}) AS service""",
            f"{pod} AS pod",
            "metric.name AS name",
            """CASE WHEN metric.gauge IS NOT NULL THEN 'gauge'
                WHEN metric.sum.isMonotonic THEN 'counter' ELSE 'sum' END AS kind""",
            f"{moment('point.timeUnixNano')} AS time",
            """coalesce(point.asDouble, CAST(point.asInt AS DOUBLE)) * coalesce(base.col2, 1D)
                AS value""",
            "coalesce(base.col1, nullif(metric.unit, '')) AS unit",
            f"{named('point.attributes')} AS attributes",
            *(*CAME, "copies"),
        )
        .where("value IS NOT NULL")
    )


def events(messages: DataFrame) -> DataFrame:
    """One row per state of a Kubernetes event; an event that repeats counts on."""
    rows = _records(messages, EVENTS, "resourceLogs", "scopeLogs").select(
        *CAME, F.explode("scope.logRecords").alias("log")
    )
    opened = (
        rows.withColumn("event", F.expr(f"{field('log.body.kvlistValue.values', 'object')}"))
        .withColumn("event", F.expr("event.kvlistValue.values"))
        .withColumn("about", F.expr(f"{field('event', 'involvedObject')}.kvlistValue.values"))
        .withColumn("meta", F.expr(f"{field('event', 'metadata')}.kvlistValue.values"))
    )
    times = [f"{field('event', key)}.stringValue" for key in ("lastTimestamp", "eventTime")]
    created = f"{field('meta', 'creationTimestamp')}.stringValue"
    found = opened.selectExpr(
        f"{field('about', 'name')}.stringValue AS object",
        f"{field('about', 'kind')}.stringValue AS object_kind",
        f"""coalesce({", ".join(f"try_to_timestamp({t})" for t in (*times, created))},
            {moment("log.observedTimeUnixNano")}) AS time""",
        f"lower({field('event', 'type')}.stringValue) AS type",
        f"{field('event', 'reason')}.stringValue AS reason",
        f"{field('event', 'message')}.stringValue AS message",
        f"CAST({field('event', 'count')}.intValue AS BIGINT) AS count",
        f"{field('meta', 'name')}.stringValue AS event_name",
        *CAME,
    ).withColumn("service", F.expr(owner("object")))
    return once(found, "source", "event_name", "object", "reason", "message", "time", "count")


def changes(messages: DataFrame) -> DataFrame:
    """One row per change of the shop."""
    parsed = once_sent(messages).select(
        F.from_json("message", CHANGE).alias("change"), *CAME, "copies"
    )
    return parsed.selectExpr(
        "to_timestamp(change.ts) AS time",
        *("change.kind AS kind", "change.target AS target", "change.detail AS detail"),
        *(*CAME, "copies"),
    )


class Stage(NamedTuple):
    """From the messages of a topic to a table."""

    topic: str
    rows: Callable[[DataFrame], DataFrame]
    service: str  # column with the name of who it is about
    time: str  # column that decides on the day
    columns: str


STAGES = {
    STG_SPANS: Stage(
        "otel.spans",
        spans,
        *("service", "start_time"),
        f"""trace_id string, span_id string,
        parent_span_id string COMMENT 'NULL: the first span',
        service string, service_version string, name string,
        kind string COMMENT 'server: the service was called; client: it called another one',
        start_time timestamp, duration_ms double,
        status string COMMENT 'unset, ok or error', status_message string,
        attributes map<string, string>, {ALWAYS}""",
    ),
    STG_LOGS: Stage(
        "otel.logs",
        logs,
        *("service", "time"),
        f"""service string, service_version string, time timestamp,
        level string COMMENT 'trace, debug, info, warn, error, fatal or unknown',
        message string COMMENT 'Without the JSON around it that some services write',
        template_id string COMMENT 'Same for messages that differ only in words with a digit',
        logger string, trace_id string, span_id string,
        attributes map<string, string>, {ALWAYS}""",
    ),
    STG_METRICS: Stage(
        "otel.metrics",
        metrics,
        *("service", "time"),
        f"""service string COMMENT 'Or its container; NULL for a Kafka group',
        pod string, name string,
        kind string COMMENT 'gauge; counter: only grows; sum: goes up and down',
        time timestamp, value double,
        unit string COMMENT 'Times in s, sizes in By, shares in 1',
        attributes map<string, string>, {ALWAYS}""",
    ),
    STG_EVENTS: Stage(
        "k8s.events",
        events,
        *("service", "time"),
        f"""service string, object string, object_kind string, time timestamp,
        type string COMMENT 'normal or warning', reason string, message string,
        count bigint COMMENT 'How often Kubernetes saw it so far', event_name string, {ALWAYS}""",
    ),
    STG_CHANGES: Stage(
        "change.events",
        changes,
        *("target", "time"),
        f"""time timestamp, kind string COMMENT 'deploy, config, flag or scale',
        target string COMMENT 'Service, or name of the flag', detail string, {ALWAYS}""",
    ),
}


def dead_letters(judged: DataFrame, topic: str, day: date, any_there: bool) -> dict[str, int]:
    """Keep the messages of a day of arrival that break their contract, with the reason."""
    spark = judged.sparkSession
    judged = judged if any_there else judged.limit(0)  # checking them all again takes long
    ensure(
        spark,
        DEAD_LETTERS,
        """topic string, source string, origin string, offset bigint,
        job string COMMENT 'Who refused it', reason string, failed_at timestamp,
        payload string COMMENT 'The message as it was', arrived timestamp,
        day date COMMENT 'Day of arrival'""",
        "topic, day",
    )
    refused = judged.where((F.col("day") == day) & F.col("problem").isNotNull()).select(
        F.lit(topic).alias("topic"),
        *("source", "origin", "offset"),
        F.lit("silver").alias("job"),
        F.col("problem").alias("reason"),
        F.current_timestamp().alias("failed_at"),
        F.col("message").alias("payload"),
        *("arrived", "day"),
    )
    replace(refused.coalesce(1), DEAD_LETTERS, topic=topic, day=str(day))
    kept = spark.table(DEAD_LETTERS).where((F.col("topic") == topic) & (F.col("day") == day))
    return {"dead_letters": kept.count()}


def stage(spark: SparkSession, day: date, table: str) -> dict[str, int]:
    """All rows whose own time is on a day. Load the day after it first; it has the latest."""
    topic, rows, service, time, columns = STAGES[table]
    ensure(spark, table, columns, "day")
    begin = datetime(day.year, day.month, day.day, tzinfo=UTC)
    small = spark.read.option("split-size", str(16 * 1024**2))  # checking takes longer than reading
    raw = small.table(RAW[topic]).where(
        F.col("day").between(day - timedelta(days=1), day + timedelta(days=1))
        & (F.col("arrived") >= begin - MARGIN)
        & (F.col("arrived") < begin + timedelta(days=1) + MARGIN)
    )
    judged = raw.withColumn("problem", problem_in(topic))
    seen = Observation()
    watched = judged.observe(seen, F.count("problem").alias("refused"))
    found = rows(watched.where("problem IS NULL")).withColumn("day", F.to_date(time))
    mine = found.where((F.col("day") == day) & ~F.col(service).eqNullSafe(SMOKE))
    replace(mine.sortWithinPartitions(service, time), table, day=str(day))
    refused = dead_letters(judged, topic, day, any_there=seen.get["refused"] > 0)
    [counts] = (
        spark.table(table)
        .where(F.col("day") == day)
        .agg(F.count("*").alias("rows"), F.coalesce(F.sum("copies"), F.lit(0)).alias("copies"))
        .collect()
    )
    return {"rows": counts.rows, "duplicates_removed": counts.copies - counts.rows, **refused}
