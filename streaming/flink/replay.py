"""Send the messages of a generated day to Kafka, in the order and with the times of their arrival.

`replay.py 2026-11-02 replay.` fills the topics `replay.otel.spans` and so on. Flink's jobs then see
that day as if it had just been. Half an hour of the days before and after comes too, since spans
cross midnight.

Flink's time stands still where a topic ends, and changes are rare. So one more change follows, of a
service that no job counts.
"""

import json
import os
import sys
from datetime import date, datetime, timedelta

from pyflink.table import EnvironmentSettings, TableEnvironment

from streaming.flink.connect import catalog, kafka_options
from streaming.flink.otlp import SMOKE

AROUND = timedelta(minutes=30)
CHANGES = "change.events"
TOPICS = {  # and their tables in bronze
    "otel.spans": "raw_spans",
    "otel.logs": "raw_logs",
    "otel.metrics": "raw_metrics",
    CHANGES: "raw_changes",
}


def statements(day: date, prefix: str, env: dict[str, str]) -> tuple[list[str], list[str]]:
    """The topics with a time for each message, and the queries that fill them."""
    begin = datetime(day.year, day.month, day.day) - AROUND
    end = begin + timedelta(days=1) + 2 * AROUND
    last = {"ts": f"{end:%Y-%m-%dT%H:%M:%SZ}", "kind": "deploy", "target": SMOKE, "detail": "end"}
    tables, queries = [catalog(env)], []
    for topic, table in TOPICS.items():
        tables.append(f"""CREATE TEMPORARY TABLE {table} (
            message STRING, came TIMESTAMP_LTZ(3) METADATA FROM 'timestamp'
        ) WITH ({kafka_options(env)}, 'topic' = '{prefix}{topic}', 'format' = 'raw',
            'properties.compression.type' = 'zstd')""")
        final = f"UNION ALL SELECT '{json.dumps(last)}', TO_TIMESTAMP_LTZ({_ms(end)}, 3), '~', 0"
        queries.append(f"""INSERT INTO {table} SELECT message, came FROM (
            SELECT message, CAST(arrived AS TIMESTAMP_LTZ(3)) AS came, origin, `offset`
            FROM lake.bronze.{table}
            WHERE source = 'generator'
                AND `day` BETWEEN DATE '{begin:%Y-%m-%d}' AND DATE '{end:%Y-%m-%d}'
                AND arrived >= TO_TIMESTAMP_LTZ({_ms(begin)}, 3)
                AND arrived < TO_TIMESTAMP_LTZ({_ms(end)}, 3)
            {final if topic == CHANGES else ""}
        ) ORDER BY came, origin, `offset`""")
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
