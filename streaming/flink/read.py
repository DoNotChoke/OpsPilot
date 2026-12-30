"""What `log_templates` and `change_cep` share: reading messages, refusing them, and the start."""

import os
from collections.abc import Callable, Iterable, Iterator, Mapping
from datetime import UTC, datetime
from typing import Any

from pyflink.common import Row, Types
from pyflink.datastream import DataStream, OutputTag, StreamExecutionEnvironment
from pyflink.datastream.functions import ProcessFunction, RuntimeContext
from pyflink.table import Schema, StreamTableEnvironment, Table

from streaming.flink.connect import kafka_options

REFUSED = Types.ROW_NAMED(
    ["topic", "partition", "offset", "reason", "failed_at", "payload"],
    [Types.STRING(), Types.INT(), Types.LONG(), Types.STRING(), Types.STRING(), Types.STRING()],
)
DEAD = OutputTag("dead_letters", REFUSED)
Parse = Callable[[str, str, int], tuple[Iterable[tuple[Any, ...]], str | None]]


def messages(env: Mapping[str, str], job: str, prefix: str, *topics: str) -> str:
    """The statement for the topics that a job reads, with the time at which Kafka got a message."""
    return f"""CREATE TEMPORARY TABLE messages (
            topic STRING METADATA VIRTUAL,
            message STRING,
            `partition` INT METADATA VIRTUAL,
            `offset` BIGINT METADATA VIRTUAL,
            came TIMESTAMP_LTZ(3) METADATA FROM 'timestamp' VIRTUAL,
            WATERMARK FOR came AS came - INTERVAL '5' SECOND
        ) WITH ({kafka_options(env)}, 'topic' = '{";".join(prefix + topic for topic in topics)}',
            'format' = 'raw', 'properties.group.id' = '{prefix}{job}',
            'scan.startup.mode' = 'earliest-offset', 'scan.watermark.idle-timeout' = '1 min')"""


def _refused_from(topic: str) -> str:
    """The table for what a topic held and the job refused."""
    return f"dead_{topic.replace('.', '_')}"


def dead_letters(env: Mapping[str, str], prefix: str, *topics: str) -> list[str]:
    """The statements for the topics of what is refused, one for each that the job reads."""
    return [
        f"""CREATE TEMPORARY TABLE {_refused_from(topic)} (
            topic STRING, `partition` INT, `offset` BIGINT, job STRING, reason STRING,
            failed_at STRING, payload STRING
        ) WITH ({kafka_options(env)}, 'topic' = '{prefix}{topic}.dlq', 'format' = 'json')"""
        for topic in topics
    ]


def refuse(job: str, *topics: str) -> list[str]:
    """The queries from the view `refused` to these topics."""
    return [
        f"""INSERT INTO {_refused_from(topic)}
        SELECT topic, `partition`, `offset`, '{job}', reason, failed_at, payload
        FROM refused WHERE topic = '{topic}'"""
        for topic in topics
    ]


class Read(ProcessFunction):  # type: ignore[misc]
    """What a message holds for the job. What breaks its contract goes to the dead letters."""

    def __init__(self, parse: Parse, prefix: str) -> None:
        """The rules of the job, and what is before the names of its topics in a test."""
        self.parse, self.prefix = parse, prefix

    def open(self, runtime_context: RuntimeContext) -> None:
        """Count what is refused."""
        self.refused = runtime_context.get_metrics_group().counter("refused_messages")

    def process_element(self, value: Row, ctx: ProcessFunction.Context) -> Iterator[Any]:
        """One message; its timestamp is the time at which Kafka got it."""
        topic = value["topic"].removeprefix(self.prefix)
        found, reason = self.parse(topic, value["message"], ctx.timestamp())
        if reason:
            self.refused.inc()
            now = f"{datetime.now(UTC):%Y-%m-%dT%H:%M:%S}Z"
            place = (value["partition"], value["offset"])
            yield DEAD, Row(topic, *place, reason, now, value["message"])
        for each in found:
            yield Row(*each)


def timed(sql: StreamTableEnvironment, rows: DataStream, column: str) -> Table:
    """Rows of a step in Python as a table, whose time is in the column `<column>_ms`."""
    schema = (
        Schema.new_builder()
        .column_by_expression(column, f"TO_TIMESTAMP_LTZ({column}_ms, 3)")
        .watermark(column, "SOURCE_WATERMARK()")
        .build()
    )
    return sql.from_data_stream(rows, schema)


def run(
    name: str,
    statements: Callable[[dict[str, str], str], list[str]],
    build: Callable[[StreamTableEnvironment, str], None],
    inserts: Callable[[str], list[str]],
    prefix: str = "",
) -> None:
    """Make a job from its tables, its steps and what it writes, and hand it to the cluster."""
    env = StreamExecutionEnvironment.get_execution_environment()
    sql = StreamTableEnvironment.create(env)
    sql.get_config().set("table.local-time-zone", "UTC")
    for statement in statements(dict(os.environ), prefix):
        sql.execute_sql(statement)
    build(sql, prefix)
    writes = sql.create_statement_set()
    for statement in inserts(prefix):
        writes.add_insert_sql(statement)
    writes.attach_as_datastream()
    env.execute(prefix + name)
