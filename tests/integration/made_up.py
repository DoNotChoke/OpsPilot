"""Runs a job inside the image of Flink on messages from stdin, and prints what it finds.

Lines of JSON: topic, message and the time at which it came. The last one only moves the time on.
"""

import importlib
import json
import sys

from pyflink.common import Configuration, Row, Types, WatermarkStrategy
from pyflink.common.watermark_strategy import TimestampAssigner
from pyflink.datastream import StreamExecutionEnvironment
from pyflink.table import Schema, StreamTableEnvironment

COLUMNS = ["topic", "message", "partition", "offset", "came_ms"]
TYPES = [Types.STRING(), Types.STRING(), Types.INT(), Types.LONG(), Types.LONG()]


class Came(TimestampAssigner):  # type: ignore[misc]
    """The time that Kafka would have given."""

    def extract_timestamp(self, value: Row, record_timestamp: int) -> int:
        """In ms."""
        return int(value[4])


def main(job: str, view: str) -> None:
    """Print the rows of a view that the job makes."""
    settings = Configuration()
    settings.set_string("python.fn-execution.bundle.size", "1")
    env = StreamExecutionEnvironment.get_execution_environment(settings)
    env.set_parallelism(1)
    sql = StreamTableEnvironment.create(env)
    sql.get_config().set("table.local-time-zone", "UTC")
    lines = [json.loads(line) for line in sys.stdin]
    rows = [Row(topic, text, 0, n, came) for n, (topic, text, came) in enumerate(lines)]
    strategy = WatermarkStrategy.for_monotonous_timestamps().with_timestamp_assigner(Came())
    messages = env.from_collection(rows, Types.ROW_NAMED(COLUMNS, TYPES))
    schema = Schema.new_builder().watermark("came", "SOURCE_WATERMARK()")
    schema.column_by_metadata("came", "TIMESTAMP_LTZ(3)", "rowtime")
    timed = messages.assign_timestamps_and_watermarks(strategy)
    sql.create_temporary_view("messages", sql.from_data_stream(timed, schema.build()))
    importlib.import_module(f"streaming.flink.{job}.job").build(sql)
    for name in ("refused", view):
        found = sql.to_data_stream(sql.from_path(name))
        found.map(
            lambda row, name=name: f"FOUND {name} {[str(v) for v in row]}", Types.STRING()
        ).print()
    env.execute()


if __name__ == "__main__":
    main(*sys.argv[1:])
