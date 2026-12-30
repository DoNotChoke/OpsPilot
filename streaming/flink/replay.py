"""Send the messages of a generated day to Kafka, in the order and with the times of their arrival.

`replay.py 2026-11-02 replay.` fills the topics `replay.otel.spans` and so on. Flink's jobs then see
that day as if it had just been. A few minutes of the days before and after come too, since spans
cross midnight.
"""

import os
import sys
from datetime import date, datetime, timedelta

from pyflink.table import EnvironmentSettings, TableEnvironment

from streaming.flink.connect import catalog, kafka_options

AROUND = timedelta(minutes=10)
TOPICS = {  # and their tables in bronze
    "otel.spans": "raw_spans",
    "otel.logs": "raw_logs",
    "otel.metrics": "raw_metrics",
    "change.events": "raw_changes",
}


def statements(day: date, prefix: str, env: dict[str, str]) -> tuple[list[str], list[str]]:
    """The topics with a time for each message, and the queries that fill them."""
    begin = datetime(day.year, day.month, day.day) - AROUND
    end = begin + timedelta(days=1) + 2 * AROUND
    tables, queries = [catalog(env)], []
    for topic, table in TOPICS.items():
        tables.append(f"""CREATE TEMPORARY TABLE {table} (
            message STRING, came TIMESTAMP_LTZ(3) METADATA FROM 'timestamp'
        ) WITH ({kafka_options(env)}, 'topic' = '{prefix}{topic}', 'format' = 'raw',
            'properties.compression.type' = 'zstd')""")
        queries.append(f"""INSERT INTO {table} SELECT message, CAST(arrived AS TIMESTAMP_LTZ(3))
        FROM lake.bronze.{table}
        WHERE source = 'generator'
            AND `day` BETWEEN DATE '{begin:%Y-%m-%d}' AND DATE '{end:%Y-%m-%d}'
            AND arrived >= TO_TIMESTAMP_LTZ({_ms(begin)}, 3)
            AND arrived < TO_TIMESTAMP_LTZ({_ms(end)}, 3)
        ORDER BY arrived, origin, `offset`""")
    return tables, queries


def _ms(moment: datetime) -> int:
    """A time in UTC as Flink's SQL takes it."""
    return (moment - datetime(1970, 1, 1)) // timedelta(milliseconds=1)


def main(day: str, prefix: str) -> None:
    """Start the job; it ends by itself."""
    sql = TableEnvironment.create(EnvironmentSettings.in_batch_mode())
    sql.get_config().set("table.local-time-zone", "UTC")
    sql.get_config().set("pipeline.name", f"replay of {day}")
    tables, queries = statements(date.fromisoformat(day), prefix, dict(os.environ))
    for statement in tables:
        sql.execute_sql(statement)
    writes = sql.create_statement_set()
    for query in queries:
        writes.add_insert_sql(query)
    writes.execute()


if __name__ == "__main__":
    main(*sys.argv[1:])
