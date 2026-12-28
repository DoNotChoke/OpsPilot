"""The join by user, once as it is and once spread over minutes (P2-05)."""

import json
from datetime import UTC, datetime, timedelta

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from pyspark.sql import SparkSession

from lakehouse.spark.skew import OF_MINUTE, OF_USER, recent
from scripts.skew import Stage, join_stage

START = datetime(2026, 11, 2, tzinfo=UTC)


@pytest.mark.parametrize("keys", [OF_USER, OF_MINUTE])
@settings(
    max_examples=15,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
@given(calls=st.lists(st.tuples(st.sampled_from("ab"), st.integers(0, 200)), min_size=1))
def test_both_ways_count_the_last_minute(
    spark: SparkSession, keys: list[str], calls: list[tuple[str, int]]
) -> None:
    """The faster way must not lose or add a request, also between two minutes."""
    rows = [(str(n), user, START + timedelta(seconds=at)) for n, (user, at) in enumerate(calls)]
    frame = spark.createDataFrame(rows, "span_id string, user string, time timestamp")
    expected = {
        str(n): sum(other == user and at - 60 < before <= at for other, before in calls)
        for n, (user, at) in enumerate(calls)
    }
    assert {row.span_id: row.requests for row in recent(frame, keys).collect()} == expected


def test_the_join_is_found_in_the_event_log() -> None:
    """Not the stage that reads the table, and not the short one after the join."""

    def task(stage: int, rows: int, ms: int) -> str:
        """The end of a task."""
        shuffle = {"Total Records Read": rows}
        metrics = {"Executor Run Time": ms, "Shuffle Read Metrics": shuffle}
        return json.dumps(
            {"Event": "SparkListenerTaskEnd", "Stage ID": stage, "Task Metrics": metrics}
        )

    events = [json.dumps({"Event": "SparkListenerLogStart"}), task(0, 0, 90_000)]
    events += [task(1, 10, 1000), task(1, 80, 9000), task(1, 12, 1000), task(2, 5, 100)]
    assert join_stage(events) == Stage(3, 80, 12, 9.0, 11.0)
