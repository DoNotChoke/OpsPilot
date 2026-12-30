"""`change_cep`: changes of a service, and trouble that began within ten minutes after one.

Reads spans, metrics and changes, writes to the table `lake.gold.stream_change` and to the topic
`features.service_window`. SQL counts the signs of each minute, Python says when trouble began, and
MATCH_RECOGNIZE finds "a change, then trouble". It raises no alert: a change shortly before trouble
only makes a service a stronger suspect.
"""

import sys
from collections.abc import Iterator

from pyflink.common import Row, Types
from pyflink.datastream.functions import KeyedProcessFunction, RuntimeContext
from pyflink.datastream.state import ValueStateDescriptor
from pyflink.table import StreamTableEnvironment

from streaming.flink.change_cep.trouble import CHANGES, METRICS, SPANS, Counts, read, step
from streaming.flink.connect import catalog, iso, service_window, table
from streaming.flink.read import DEAD, Read, dead_letters, messages, refuse, run, timed

NAME = "change_cep"
TABLE = "stream_change"
SIGN = Types.ROW_NAMED(
    ["service", "what", "id", "failed", "number", "known_ms"],
    [*[Types.STRING()] * 3, Types.BOOLEAN(), Types.DOUBLE(), Types.LONG()],
)
EVENT = Types.ROW_NAMED(
    ["service", "what", "at_ms", "detail", "told_ms"],
    [Types.STRING(), Types.STRING(), Types.LONG(), Types.STRING(), Types.LONG()],
)
# Of several changes in a minute the last one counts; its time stands before its text.
COUNT = """SELECT service, MIN(known_ms) AS some_ms,
    COUNT(DISTINCT id) FILTER (WHERE what = 'in') AS requests,
    COUNT(DISTINCT id) FILTER (WHERE what = 'in' AND failed) AS failed,
    COUNT(DISTINCT id) FILTER (WHERE what = 'asked') AS asked,
    COUNT(DISTINCT id) FILTER (WHERE what = 'asked' AND failed) AS asked_failed,
    MAX(number) FILTER (WHERE what = 'desired') AS desired,
    MAX(number) FILTER (WHERE what = 'available') AS available,
    MIN(number) FILTER (WHERE what = 'ready') AS least_ready,
    MAX(CAST(known_ms AS STRING) || ' ' || id) FILTER (WHERE what = 'change') AS changed,
    window_time
    FROM TABLE(TUMBLE(TABLE signs, DESCRIPTOR(known), INTERVAL '1' MINUTE))
    GROUP BY service, window_start, window_end, window_time"""
# The rows of the table `events` are only changes and beginnings of trouble. So what directly
# follows a change is the first trouble after it, unless there was another change before that.
MATCH = """SELECT * FROM events MATCH_RECOGNIZE (
    PARTITION BY service ORDER BY told, at_ms
    MEASURES C.at_ms AS changed_ms, C.detail AS detail, T.at_ms AS trouble_ms
    ONE ROW PER MATCH AFTER MATCH SKIP PAST LAST ROW
    PATTERN (C T) WITHIN INTERVAL '30' MINUTE
    DEFINE C AS C.what = 'change',
        T AS T.what = 'trouble' AND T.at_ms - C.at_ms <= 600000
)"""


class Watch(KeyedProcessFunction):  # type: ignore[misc]
    """Goes through the minutes of a service and tells of changes and of new trouble."""

    def open(self, runtime_context: RuntimeContext) -> None:
        """What Flink keeps for each service."""
        kept = ValueStateDescriptor("seen", Types.PICKLED_BYTE_ARRAY())
        self.seen = runtime_context.get_state(kept)

    def process_element(self, value: Row, ctx: KeyedProcessFunction.Context) -> Iterator[Row]:
        """The signs of one minute. They come in the order of time."""
        service, some_ms, *counts, changed, _ = value
        if changed:
            at, _, detail = changed.partition(" ")
            yield Row(service, "change", int(at), detail, ctx.timestamp())
        seen, began = step(self.seen.value(), some_ms // 60_000 * 60_000, Counts(*counts))
        self.seen.update(seen)
        for at in began:
            yield Row(service, "trouble", at, "", ctx.timestamp())


def statements(env: dict[str, str], prefix: str) -> list[str]:
    """Everything that the job reads and writes. Tests give a prefix."""
    return [
        messages(env, NAME, prefix, SPANS, METRICS, CHANGES),
        *dead_letters(env, prefix, METRICS, CHANGES),
        service_window(env, prefix, "last_change STRING, trouble_after_change BOOLEAN"),
        catalog(env),
        "CREATE DATABASE IF NOT EXISTS lake.gold",
        f"""CREATE TABLE IF NOT EXISTS {table(TABLE, prefix)} (
            service STRING, changed_at TIMESTAMP_LTZ(6), detail STRING,
            trouble_at TIMESTAMP_LTZ(6) COMMENT
                'Each change has a row without it, and one more if trouble began soon',
            written_at TIMESTAMP_LTZ(6), `day` DATE
        ) PARTITIONED BY (`day`)""",
    ]


def inserts(prefix: str) -> list[str]:
    """What goes from the job to Kafka and to the lakehouse."""
    return [
        *refuse(NAME, METRICS, CHANGES),
        f"""INSERT INTO features SELECT service,
        {iso("in_ms - MOD(in_ms, 60000)")}, '{NAME}', IF(trouble, 1, 0),
        ROW({iso("changed_ms")}, trouble) FROM changes""",
        f"""INSERT INTO {table(TABLE, prefix)} SELECT service, TO_TIMESTAMP_LTZ(changed_ms, 3),
        detail, IF(trouble, TO_TIMESTAMP_LTZ(at_ms, 3), CAST(NULL AS TIMESTAMP_LTZ(3))),
        CURRENT_TIMESTAMP, CAST(TO_TIMESTAMP_LTZ(changed_ms, 3) AS DATE) FROM changes""",
    ]


def build(sql: StreamTableEnvironment, prefix: str = "") -> None:
    """From the table `messages` to the views `refused` and `changes`."""
    found = sql.to_data_stream(sql.from_path("messages")).process(Read(read, prefix), SIGN)
    signs = found.uid("read").name("read signs")
    sql.create_temporary_view("refused", signs.get_side_output(DEAD))
    sql.create_temporary_view("signs", timed(sql, signs, "known"))
    events = (
        sql.to_data_stream(sql.sql_query(COUNT))
        .key_by(lambda row: row[0], Types.STRING())
        .process(Watch(), EVENT)
        .uid("watch")
        .name("trouble of services")
    )
    sql.create_temporary_view("events", timed(sql, events, "told"))
    sql.create_temporary_view("blamed", sql.sql_query(MATCH))
    sql.create_temporary_view(
        "changes",  # each change, and once more with the trouble after it
        sql.sql_query("""SELECT service, at_ms AS changed_ms, detail, at_ms, FALSE AS trouble,
            at_ms AS in_ms FROM events WHERE what = 'change'
        UNION ALL SELECT service, changed_ms, detail, trouble_ms, TRUE,
            trouble_ms - 1 FROM blamed"""),
    )


if __name__ == "__main__":
    run(NAME, statements, build, inserts, *sys.argv[1:])
