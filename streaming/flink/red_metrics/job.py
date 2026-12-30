"""`red_metrics`: rate, errors and duration per service and minute, while the spans arrive.

Reads `otel.spans`, writes to the table `lake.gold.stream_service_minute` and to the topic
`features.service_window`. Time goes on with the messages in Kafka, not with the clock. Each row is
the total of its minute, so of several rows for one minute the one with the most requests counts.
Without a checkpoint the job begins with the oldest message and tells the same minutes again.
"""

import os
import sys
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

from pyflink.common import Row, Types
from pyflink.datastream import OutputTag, StreamExecutionEnvironment
from pyflink.datastream.functions import KeyedProcessFunction, ProcessFunction, RuntimeContext
from pyflink.datastream.state import MapStateDescriptor
from pyflink.table import StreamTableEnvironment

from streaming.flink.connect import catalog, kafka_options
from streaming.flink.red_metrics.red import FIRST, LATE, MINUTE, TOPIC, Minutes, read

NAME = "red_metrics"
SPAN = Types.TUPLE([Types.STRING(), Types.LONG(), Types.STRING(), Types.DOUBLE(), Types.BOOLEAN()])
REFUSED = Types.ROW_NAMED(
    ["partition", "offset", "reason", "failed_at", "payload"],
    [Types.INT(), Types.LONG(), Types.STRING(), Types.STRING(), Types.STRING()],
)
MINUTES = Types.ROW_NAMED(
    ["service", "minute_ms", "revision", "requests", "errors", "p50_ms", "p95_ms", "p99_ms"],
    [Types.STRING(), Types.LONG(), Types.INT(), Types.LONG(), Types.LONG(), *[Types.DOUBLE()] * 3],
)
DEAD = OutputTag("dead_letters", REFUSED)


class Read(ProcessFunction):  # type: ignore[misc]
    """From messages to spans. What does not count goes to the dead letters."""

    def open(self, runtime_context: RuntimeContext) -> None:
        """Count what is refused."""
        self.refused = runtime_context.get_metrics_group().counter("refused_messages")

    def process_element(self, value: Row, ctx: ProcessFunction.Context) -> Iterator[Any]:
        """One message; its timestamp is the time at which Kafka got it."""
        spans, reason = read(value["message"], ctx.timestamp())
        if reason:
            self.refused.inc()
            now = f"{datetime.now(UTC):%Y-%m-%dT%H:%M:%S}Z"
            yield DEAD, Row(value["partition"], value["offset"], reason, now, value["message"])
        for span in spans:
            yield tuple(span)


class Tell(KeyedProcessFunction):  # type: ignore[misc]
    """The minutes of one service. Each is told soon after its end, and again if more spans came."""

    def open(self, runtime_context: RuntimeContext) -> None:
        """What Flink keeps for each service."""
        span = Types.TUPLE([Types.DOUBLE(), Types.BOOLEAN()])
        told = Types.TUPLE([Types.INT(), Types.INT()])
        self.minutes = Minutes(
            runtime_context.get_map_state(MapStateDescriptor("spans", Types.STRING(), span)),
            runtime_context.get_map_state(MapStateDescriptor("told", Types.LONG(), told)),
        )
        self.missed = runtime_context.get_metrics_group().counter("missed_spans")

    def process_element(self, value: Any, ctx: KeyedProcessFunction.Context) -> None:
        """Keep a span and set the two times at which its minute is told."""
        _, minute, *span = value
        end, clock = minute + MINUTE, ctx.timer_service()
        if clock.current_watermark() >= end + LATE:  # a partition was silent and then had old ones
            self.missed.inc()
            return
        self.minutes.add(minute, *span)
        for moment in (end + FIRST, end + LATE):
            if clock.current_watermark() < moment:
                clock.register_event_time_timer(moment)

    def on_timer(self, timestamp: int, ctx: KeyedProcessFunction.OnTimerContext) -> Iterator[Row]:
        """Tell what is due."""
        for minute, revision, numbers in self.minutes.due(timestamp):
            yield Row(ctx.get_current_key(), minute, revision, *numbers)


def table(prefix: str) -> str:
    """The table for the minutes; the prefix of a test ends with a dot, which a name cannot have."""
    return f"lake.gold.{prefix.replace('.', '_')}stream_service_minute"


def tables(env: dict[str, str], prefix: str = "") -> list[str]:
    """The statements for everything that the job reads and writes. Tests give a prefix."""
    kafka = kafka_options(env)
    return [
        f"""CREATE TEMPORARY TABLE spans (
            message STRING,
            `partition` INT METADATA VIRTUAL,
            `offset` BIGINT METADATA VIRTUAL,
            came TIMESTAMP_LTZ(3) METADATA FROM 'timestamp' VIRTUAL,
            WATERMARK FOR came AS came - INTERVAL '5' SECOND
        ) WITH ({kafka}, 'topic' = '{prefix}{TOPIC}', 'format' = 'raw',
            'properties.group.id' = '{prefix}{NAME}', 'scan.startup.mode' = 'earliest-offset',
            'scan.watermark.idle-timeout' = '1 min')""",
        f"""CREATE TEMPORARY TABLE dead_letters (
            topic STRING, `partition` INT, `offset` BIGINT, job STRING, reason STRING,
            failed_at STRING, payload STRING
        ) WITH ({kafka}, 'topic' = '{prefix}{TOPIC}.dlq', 'format' = 'json')""",
        f"""CREATE TEMPORARY TABLE features (
            service STRING, `minute` STRING, job STRING, revision INT,
            features ROW<requests BIGINT, errors BIGINT, p50_ms DOUBLE, p95_ms DOUBLE,
                p99_ms DOUBLE>
        ) WITH ({kafka}, 'topic' = '{prefix}features.service_window', 'key.format' = 'raw',
            'key.fields' = 'service', 'value.format' = 'json')""",
        catalog(env),
        "CREATE DATABASE IF NOT EXISTS lake.gold",
        f"""CREATE TABLE IF NOT EXISTS {table(prefix)} (
            service STRING, `minute` TIMESTAMP_LTZ(6),
            revision INT COMMENT '1 if spans came after the minute was told',
            requests BIGINT COMMENT 'Of several rows for a minute, the one with the most counts',
            errors BIGINT, p50_ms DOUBLE, p95_ms DOUBLE, p99_ms DOUBLE,
            written_at TIMESTAMP_LTZ(6), `day` DATE
        ) PARTITIONED BY (`day`)""",
    ]


def inserts(prefix: str = "") -> list[str]:
    """What goes from the job to Kafka and to the lakehouse."""
    return [
        f"""INSERT INTO dead_letters
        SELECT '{TOPIC}', `partition`, `offset`, '{NAME}', reason, failed_at, payload
        FROM refused""",
        f"""INSERT INTO features SELECT service,
        DATE_FORMAT(TO_TIMESTAMP_LTZ(minute_ms, 3), 'yyyy-MM-dd''T''HH:mm:ss''Z'''),
        '{NAME}', revision, ROW(requests, errors, p50_ms, p95_ms, p99_ms) FROM minutes""",
        f"""INSERT INTO {table(prefix)} SELECT service, TO_TIMESTAMP_LTZ(minute_ms, 3),
        revision, requests, errors, p50_ms, p95_ms, p99_ms, CURRENT_TIMESTAMP,
        CAST(TO_TIMESTAMP_LTZ(minute_ms, 3) AS DATE) FROM minutes""",
    ]


def main(prefix: str = "") -> None:
    """Build the job and hand it to the cluster."""
    env = StreamExecutionEnvironment.get_execution_environment()
    sql = StreamTableEnvironment.create(env)
    sql.get_config().set("table.local-time-zone", "UTC")
    for statement in tables(dict(os.environ), prefix):
        sql.execute_sql(statement)
    messages = sql.to_data_stream(sql.from_path("spans"))
    spans = messages.process(Read(), SPAN).uid("read").name("read spans")
    minutes = (
        spans.key_by(lambda span: span[0], Types.STRING())
        .process(Tell(), MINUTES)
        .uid("minutes")
        .name("minutes of services")
    )
    sql.create_temporary_view("refused", spans.get_side_output(DEAD))
    sql.create_temporary_view("minutes", minutes)
    writes = sql.create_statement_set()
    for statement in inserts(prefix):
        writes.add_insert_sql(statement)
    writes.attach_as_datastream()
    env.execute(prefix + NAME)


if __name__ == "__main__":
    main(*sys.argv[1:])
