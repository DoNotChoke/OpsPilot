"""`log_templates`: how often a service writes each template of a log message, and which are new.

Reads `otel.logs`, writes to the table `lake.gold.stream_template_minute` and to the topic
`features.service_window`. What was seen before is part of the state, so after a crash a template is
not new again. Without a state the job begins with the oldest message in Kafka; for a day after the
first log of a service it then calls nothing new, as Spark does.
"""

import sys
from collections.abc import Iterator

from pyflink.common import Row, Types
from pyflink.datastream.functions import KeyedProcessFunction, RuntimeContext
from pyflink.datastream.state import MapStateDescriptor, ValueStateDescriptor
from pyflink.table import StreamTableEnvironment

from streaming.flink.connect import catalog, iso, service_window, table
from streaming.flink.log_templates.templates import TOPIC, is_new, read
from streaming.flink.read import DEAD, Read, dead_letters, messages, refuse, run, timed

NAME = "log_templates"
TABLE = "stream_template_minute"
LOG = Types.ROW_NAMED(
    ["service", "template_id", "message", "id", "known_ms"],
    [*[Types.STRING()] * 4, Types.LONG()],
)
COUNTED = Types.ROW_NAMED(
    ["service", "minute_ms", "template_id", "records", "first_ms", "message", "fresh", "told_ms"],
    [
        *(Types.STRING(), Types.LONG(), Types.STRING(), Types.LONG(), Types.LONG()),
        *(Types.STRING(), Types.INT(), Types.LONG()),
    ],
)
# Copies of a message have the same ids, so they count once if they come in the same minute.
COUNT = """SELECT service, template_id, MIN(known_ms) AS first_ms, COUNT(DISTINCT id) AS records,
    MIN(message) AS message, window_time
    FROM TABLE(TUMBLE(TABLE logs, DESCRIPTOR(known), INTERVAL '1' MINUTE))
    GROUP BY service, template_id, window_start, window_end, window_time"""


class Know(KeyedProcessFunction):  # type: ignore[misc]
    """The templates that a service has written so far."""

    def open(self, runtime_context: RuntimeContext) -> None:
        """What Flink keeps for each service."""
        self.first = runtime_context.get_map_state(
            MapStateDescriptor("first", Types.STRING(), Types.LONG())
        )
        self.since = runtime_context.get_state(ValueStateDescriptor("since", Types.LONG()))

    def process_element(self, value: Row, ctx: KeyedProcessFunction.Context) -> Iterator[Row]:
        """One template in one minute."""
        service, template, first_ms, records, message, _ = value
        minute = first_ms // 60_000 * 60_000
        since = min(first_ms, self.since.value() or first_ms)
        self.since.update(since)
        first = not self.first.contains(template)
        if first:
            self.first.put(template, first_ms)
        new = (first_ms, message) if first else (None, None)
        fresh = is_new(first, minute, since)
        yield Row(service, minute, template, records, *new, fresh, ctx.timestamp())


def statements(env: dict[str, str], prefix: str) -> list[str]:
    """Everything that the job reads and writes. Tests give a prefix."""
    return [
        messages(env, NAME, prefix, TOPIC),
        *dead_letters(env, prefix, TOPIC),
        service_window(env, prefix, "logs BIGINT, templates BIGINT, new_templates INT"),
        catalog(env),
        "CREATE DATABASE IF NOT EXISTS lake.gold",
        f"""CREATE TABLE IF NOT EXISTS {table(TABLE, prefix)} (
            service STRING, `minute` TIMESTAMP_LTZ(6), template_id STRING, records BIGINT,
            first_at TIMESTAMP_LTZ(6) COMMENT 'Only if the service had never written it before',
            message STRING COMMENT 'Only then', written_at TIMESTAMP_LTZ(6), `day` DATE
        ) PARTITIONED BY (`day`)""",
    ]


def inserts(prefix: str) -> list[str]:
    """What goes from the job to Kafka and to the lakehouse."""
    return [
        *refuse(NAME, TOPIC),
        f"""INSERT INTO features SELECT service,
        {iso("minute_ms")}, '{NAME}', 0, ROW(SUM(records), COUNT(*), SUM(fresh))
        FROM TABLE(TUMBLE(TABLE counted, DESCRIPTOR(told), INTERVAL '1' MINUTE))
        GROUP BY service, minute_ms, window_start, window_end""",
        f"""INSERT INTO {table(TABLE, prefix)} SELECT service, TO_TIMESTAMP_LTZ(minute_ms, 3),
        template_id, records, TO_TIMESTAMP_LTZ(first_ms, 3), message, CURRENT_TIMESTAMP,
        CAST(TO_TIMESTAMP_LTZ(minute_ms, 3) AS DATE) FROM counted""",
    ]


def build(sql: StreamTableEnvironment, prefix: str = "") -> None:
    """From the table `messages` to the views `refused` and `counted`."""
    found = sql.to_data_stream(sql.from_path("messages")).process(Read(read, prefix), LOG)
    logs = found.uid("read").name("read logs")
    sql.create_temporary_view("refused", logs.get_side_output(DEAD))
    sql.create_temporary_view("logs", timed(sql, logs, "known"))
    counted = (
        sql.to_data_stream(sql.sql_query(COUNT))
        .key_by(lambda row: row[0], Types.STRING())
        .process(Know(), COUNTED)
        .uid("known")
        .name("templates of services")
    )
    sql.create_temporary_view("counted", timed(sql, counted, "told"))


if __name__ == "__main__":
    run(NAME, statements, build, inserts, *sys.argv[1:])
