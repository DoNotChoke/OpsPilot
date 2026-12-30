"""Flink against Spark, with the rules of `red_metrics` in place of a running Flink."""

from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from random import Random
from typing import Any

import pytest
from pyspark.sql import DataFrame, SparkSession
from pyspark.sql import functions as F

from lakehouse.spark import reconcile
from lakehouse.spark.bronze import GENERATOR
from streaming.flink.red_metrics.red import read, red
from tests.spark.test_spans import message, span

DAY = date(2026, 11, 2)
NOON = datetime(2026, 11, 2, 12, tzinfo=UTC)
STREAM = """service string, minute timestamp, requests long, errors long,
    p50_ms double, p95_ms double, p99_ms double"""
SPANS = """service string, name string, start_time timestamp, arrived timestamp,
    kind string, status string, duration_ms double, source string"""

Arrival = tuple[int, str, datetime, datetime, float, bool]  # number, service, start, came, ms, bad


def shop(seed: int = 1) -> list[Arrival]:
    """Ten minutes of two services. One span in fifty comes minutes later, or too early."""
    dice, found = Random(seed), []
    for number in range(600):
        start = NOON + timedelta(milliseconds=dice.randrange(600_000))
        wait = dice.choice([dice.uniform(100, 400), -300]) if dice.random() < 0.02 else 1
        came = start + timedelta(milliseconds=int(wait * 1000))
        service = dice.choice(["cart", "payment"])
        found.append((number, service, start, came, dice.expovariate(0.1), dice.random() < 0.2))
    return found


def by_spark(spark: SparkSession, arrivals: list[Arrival]) -> DataFrame:
    """The spans as they are in silver."""
    rows = [
        (service, "charge", start, came, "server", "error" if bad else "ok", ms, GENERATOR)
        for _, service, start, came, ms, bad in arrivals
    ]
    return spark.createDataFrame(rows, SPANS)


def by_flink(spark: SparkSession, arrivals: list[Arrival], wrong: int = 0) -> DataFrame:
    """What the job tells: the last word about each minute, and an earlier one with less."""
    minutes: dict[tuple[str, int], list[tuple[float, bool]]] = defaultdict(list)
    for number, service, start, came, ms, bad in arrivals:
        text = span(number, start, status={"code": 2 if bad else 1})
        begin = int(start.timestamp() * 1000) * 10**6
        text |= {"startTimeUnixNano": str(begin), "endTimeUnixNano": str(begin + round(ms * 1e6))}
        counted, _ = read(message(text, service=service), int(came.timestamp() * 1000))
        for one in counted:
            minutes[service, one.minute].append((ms, bad))
    rows: list[tuple[Any, ...]] = []
    for (service, minute), spans in minutes.items():
        for part in (spans, spans[:1]):
            when = datetime.fromtimestamp(minute / 1000, UTC)
            rows.append((service, when, *red(part)))
    first = max(rows, key=lambda row: row[2])
    rows[rows.index(first)] = (*first[:2], first[2] + wrong, *first[3:])
    return spark.createDataFrame(rows, STREAM)


@pytest.mark.parametrize("seed", range(3))
def test_late_spans_explain_every_difference(spark: SparkSession, seed: int) -> None:
    """Spark with Flink's rule finds Flink's numbers, also for minutes that Flink never saw."""
    arrivals = shop(seed)
    rows = reconcile.compared(by_spark(spark, arrivals), by_flink(spark, arrivals)).collect()
    assert {row.reason for row in rows} == {None, "late"}
    assert sum(row.batch_requests for row in rows) == len(arrivals)
    for row in rows:
        assert (row.reason is None) == (row.late == 0)
        assert row.batch_requests - (row.stream_requests or 0) == row.late


def test_a_request_that_nobody_can_explain_is_named(spark: SparkSession) -> None:
    """One request too many in one minute."""
    arrivals = shop()
    rows = reconcile.compared(
        by_spark(spark, arrivals), by_flink(spark, arrivals, wrong=1)
    ).collect()
    assert [row.reason for row in rows].count("unexplained") == 1


def test_a_day_is_compared_where_both_sides_are_complete(
    spark: SparkSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Not in the first minute of the stream, nor in the last ones, where spans may still come."""
    arrivals = shop()
    by_spark(spark, arrivals).withColumn("day", F.lit(DAY)).writeTo("lake.probe.spans").create()
    by_flink(spark, arrivals).writeTo("lake.probe.stream").create()
    monkeypatch.setattr(reconcile, "STG_SPANS", "lake.probe.spans")
    monkeypatch.setattr(reconcile, "STREAMS", {GENERATOR: "lake.probe.stream", "shop": "lake.no.t"})
    for _ in range(2):  # a second run replaces the first
        found = reconcile.reconcile(spark, DAY)
        rows = spark.table(reconcile.RECONCILIATION).where(f"day = DATE'{DAY}'").collect()
        assert {row.minute.astimezone(UTC).minute for row in rows} == set(range(1, 7))
        assert found["minutes"] == len(rows) == 12
        assert found["late"] > 0 and found["unexplained"] == 0
    assert reconcile.reconcile(spark, DAY + timedelta(days=1))["minutes"] == 0
