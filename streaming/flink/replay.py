"""Send the spans of a generated day to a topic, in the order and with the times of their arrival.

`replay.py 2026-11-02 replay.otel.spans`. Flink's jobs then see that day as if it had just been. A
few minutes of the days before and after come too, since spans cross midnight.
"""

import os
import sys
from datetime import date, datetime, timedelta

from pyflink.table import EnvironmentSettings, TableEnvironment

from streaming.flink.connect import catalog, kafka_options

AROUND = timedelta(minutes=10)


def statements(day: date, topic: str, env: dict[str, str]) -> list[str]:
    """The topic with a time for each message, and the query that fills it."""
    begin = datetime(day.year, day.month, day.day) - AROUND
    end = begin + timedelta(days=1) + 2 * AROUND
    return [
        catalog(env),
        f"""CREATE TEMPORARY TABLE replay (
            message STRING, came TIMESTAMP_LTZ(3) METADATA FROM 'timestamp'
        ) WITH ({kafka_options(env)}, 'topic' = '{topic}', 'format' = 'raw',
            'properties.compression.type' = 'zstd')""",
        f"""INSERT INTO replay SELECT message, CAST(arrived AS TIMESTAMP_LTZ(3))
        FROM lake.bronze.raw_spans
        WHERE source = 'generator'
            AND `day` BETWEEN DATE '{begin:%Y-%m-%d}' AND DATE '{end:%Y-%m-%d}'
            AND arrived >= TO_TIMESTAMP_LTZ({_ms(begin)}, 3)
            AND arrived < TO_TIMESTAMP_LTZ({_ms(end)}, 3)
        ORDER BY arrived, origin, `offset`""",
    ]


def _ms(moment: datetime) -> int:
    """A time in UTC as Flink's SQL takes it."""
    return (moment - datetime(1970, 1, 1)) // timedelta(milliseconds=1)


def main(day: str, topic: str) -> None:
    """Start the job; it ends by itself."""
    sql = TableEnvironment.create(EnvironmentSettings.in_batch_mode())
    sql.get_config().set("table.local-time-zone", "UTC")
    sql.get_config().set("pipeline.name", f"replay of {day}")
    for statement in statements(date.fromisoformat(day), topic, dict(os.environ)):
        sql.execute_sql(statement)


if __name__ == "__main__":
    main(*sys.argv[1:])
