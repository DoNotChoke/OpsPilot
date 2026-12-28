"""Spans from landing to gold with a local Spark (P2-05, P2-06)."""

import gzip
import json
from collections import defaultdict
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from pyspark.errors import PySparkException
from pyspark.sql import Row, SparkSession

from generator.days import late_name, make_hour, read_hour
from generator.profile import percentile
from lakehouse.spark import main
from lakehouse.spark.bronze import RAW_SPANS, raw_spans
from lakehouse.spark.gold import FACT_SERVICE_MINUTE, fact_service_minute, service_minutes
from lakehouse.spark.silver import STG_SPANS, once, spans, stg_spans

DAY = date(2026, 10, 1)
NOON = datetime(2026, 10, 1, 12, tzinfo=UTC)


def span(number: int, start: datetime = NOON, ms: float = 5, **fields: Any) -> dict[str, Any]:
    """A span as the collector writes it."""
    begin = int(start.timestamp() * 1000) * 1_000_000
    return {
        "traceId": f"{number:032x}",
        "spanId": f"{number:016x}",
        "name": "charge",
        "kind": 2,
        "startTimeUnixNano": str(begin),
        "endTimeUnixNano": str(begin + int(ms * 1e6)),
        "status": {},
        **fields,
    }


def message(*found: dict[str, Any], service: str = "payment") -> str:
    """An OTLP message with spans of one service."""
    attributes = [{"key": "service.name", "value": {"stringValue": service}}]
    part = {
        "resource": {"attributes": attributes},
        "scopeSpans": [{"scope": {}, "spans": [*found]}],
    }
    return json.dumps({"resourceSpans": [part]})


def store(folder: Path, name: str, *lines: str) -> None:
    """A file as the generator writes it."""
    path = folder / "otel.spans" / f"{name}.jsonl.gz"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(gzip.compress("".join(f"{line}\n" for line in lines).encode()))


def arrived(spark: SparkSession, *rows: tuple[str, str, datetime]) -> Any:
    """Rows as in bronze: message, origin and time of arrival."""
    schema = "message string, origin string, arrived timestamp, source string"
    return spark.createDataFrame([(*row, "generator") for row in rows], schema)


def content(spark: SparkSession, table: str, *leave_out: str) -> list[Row]:
    """All rows of a table in a fixed order."""
    rows = spark.table(table).drop(*leave_out).collect()
    return sorted(rows, key=str)


def plain_count(folder: Path) -> dict[tuple[str, int], list[float]]:
    """Durations of the server spans per service and minute, counted without Spark."""
    seen: set[tuple[str, str]] = set()
    durations = defaultdict[tuple[str, int], list[float]](list)
    for path in sorted((folder / "otel.spans").rglob("*.gz")):
        for line in gzip.decompress(path.read_bytes()).splitlines():
            for part in json.loads(line)["resourceSpans"]:
                names = {a["key"]: a["value"] for a in part["resource"]["attributes"]}
                for each in (span for scope in part["scopeSpans"] for span in scope["spans"]):
                    key = (each["traceId"], each["spanId"])
                    if each["kind"] == 2 and key not in seen:
                        begin, end = int(each["startTimeUnixNano"]), int(each["endTimeUnixNano"])
                        minute = begin // 60_000_000_000
                        service = names["service.name"]["stringValue"]
                        durations[service, minute].append((end - begin) / 1e6)
                    seen.add(key)
    return durations


def test_a_span_becomes_columns(spark: SparkSession) -> None:
    """Every kind of value is kept as text, and what is empty is NULL."""
    attributes = [
        {"key": "http.status", "value": {"intValue": "500"}},
        {"key": "card.valid", "value": {"boolValue": True}},
        {"key": "cost", "value": {"doubleValue": 35.96}},
        {"key": "ids", "value": {"arrayValue": {"values": [{"stringValue": "a"}]}}},
        {"key": "nothing", "value": {}},
        {"key": "twice", "value": {"stringValue": "old"}},
        {"key": "twice", "value": {"stringValue": "new"}},
    ]
    failed = {"code": 2, "message": "card expired"}
    full = span(1, ms=1.25, attributes=attributes, status=failed, parentSpanId="a" * 16)
    bare = span(2, status={})
    del bare["kind"]
    first, second = (
        spans(arrived(spark, (message(full, bare), "f", NOON))).orderBy("span_id").collect()
    )
    assert (first.service, first.name, first.kind) == ("payment", "charge", "server")
    assert first.duration_ms == pytest.approx(1.25) and first.parent_span_id == "a" * 16
    assert (first.status, first.status_message) == ("error", "card expired")
    assert first.start_time.astimezone(UTC) == NOON
    assert first.attributes == {
        "http.status": "500",
        "card.valid": "true",
        "cost": "35.96",
        "ids": '{"values":[{"stringValue":"a"}]}',
        "nothing": None,
        "twice": "new",
    }
    assert (second.kind, second.status, second.parent_span_id) == ("unspecified", "unset", None)
    assert second.attributes == {} and second.status_message is None


@pytest.mark.parametrize("text", ["no json", "{}", '{"resourceLogs": []}', '{"resourceSpans": []}'])
def test_a_message_without_spans_stops_the_job(spark: SparkSession, text: str) -> None:
    """It must not vanish; the error names the file."""
    with pytest.raises(PySparkException, match=r"not a message with spans: day=1/x\.gz"):
        spans(arrived(spark, (text, "day=1/x.gz", NOON))).collect()


def test_the_first_copy_of_a_span_stays(spark: SparkSession) -> None:
    """Also if the copy is in another file. The same span id in another trace is another span."""
    later = NOON + timedelta(hours=1)
    other = {**span(1), "traceId": "f" * 32}
    rows = once(
        spans(
            arrived(
                spark,
                (message(span(1)), "late", later),
                (message(span(1), span(2)), "main", NOON),
                (message(span(1)), "main", NOON),
                (message(other), "main", NOON),
            )
        )
    ).collect()
    found = {(row.trace_id[-1], row.span_id[-1]): (row.origin, row.copies) for row in rows}
    assert found == {("1", "1"): ("main", 3), ("2", "2"): ("main", 1), ("f", "1"): ("main", 1)}


@settings(
    max_examples=8, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(copies=st.lists(st.integers(1, 5), min_size=1, max_size=12), order=st.randoms())
def test_nothing_is_lost_and_nothing_stays_twice(
    spark: SparkSession, copies: list[int], order: Any
) -> None:
    """For any number of copies in any order."""
    lines = [message(span(n)) for n, count in enumerate(copies) for _ in range(count)]
    order.shuffle(lines)
    rows = once(spans(arrived(spark, *((line, "f", NOON) for line in lines)))).collect()
    assert {int(row.span_id, 16): row.copies for row in rows} == dict(enumerate(copies))


def test_a_minute_counts_what_reached_the_service(spark: SparkSession) -> None:
    """Calls to others do not count, and a second later is another minute."""
    end = NOON + timedelta(seconds=59)
    error = {"status": {"code": 2}}
    messages = [
        message(*(span(n, end, ms=n) for n in range(1, 11)), span(11, end, ms=11, **error)),
        message(
            span(20, NOON, kind=3), span(21, NOON, kind=1), span(22, end + timedelta(seconds=1))
        ),
        message(span(30), service="cart"),
    ]
    rows = service_minutes(spans(arrived(spark, *((m, "f", NOON) for m in messages)))).collect()
    found = {(row.service, row.minute.astimezone(UTC).minute): row for row in rows}
    assert set(found) == {("payment", 0), ("payment", 1), ("cart", 0)}
    first = found["payment", 0]
    assert (first.requests, first.errors) == (11, 1)
    for share in (50, 95, 99):
        wanted = percentile(list(range(1, 12)), share / 100)
        assert first[f"p{share}_ms"] == pytest.approx(wanted)


def test_spans_belong_to_the_day_on_which_they_began(spark: SparkSession, tmp_path: Path) -> None:
    """Around midnight that is not always the day in the name of the file."""
    midnight = datetime(2026, 10, 2, tzinfo=UTC)
    before, after = midnight - timedelta(seconds=1), midnight + timedelta(seconds=1)
    store(tmp_path, "day=2026-09-30/hour=23", message(span(1, NOON - timedelta(days=1))))
    store(tmp_path, "day=2026-10-01/hour=23", message(span(2, before), span(3, after)))
    store(
        tmp_path,
        "day=2026-10-02/hour=00.from-23",
        message(span(4, before)),
        message(span(2, before)),
    )
    store(tmp_path, "day=2026-10-02/hour=00", message(span(5, before + timedelta(seconds=2))))
    for n in range(-1, 2):
        raw_spans(spark, DAY + timedelta(days=n), str(tmp_path))
    assert stg_spans(spark, DAY) == {"spans": 2, "duplicates_removed": 1}
    rows = spark.table(STG_SPANS).where(f"day = DATE'{DAY}'").collect()
    assert {int(row.span_id, 16) for row in rows} == {2, 4}
    assert stg_spans(spark, DAY + timedelta(days=1))["spans"] == 2


def test_a_second_run_changes_nothing_and_a_smaller_day_leaves_no_rest(
    spark: SparkSession, tmp_path: Path
) -> None:
    """The partition of the day is replaced; other days stay."""
    day = date(2026, 10, 10)
    noon = datetime(2026, 10, 10, 12, tzinfo=UTC)
    store(
        tmp_path,
        f"day={day}/hour=12",
        message(span(1, noon), span(2, noon)),
        message(span(2, noon)),
    )
    other = day + timedelta(days=5)
    store(tmp_path, f"day={other}/hour=12", message(span(9, noon + timedelta(days=5))))

    def everything() -> list[list[Row]]:
        """Run all jobs for both days and return the three tables."""
        for each in (day, other):
            raw_spans(spark, each, str(tmp_path))
            stg_spans(spark, each)
            fact_service_minute(spark, each)
        return [
            content(spark, RAW_SPANS, "ingested_at"),
            content(spark, STG_SPANS),
            content(spark, FACT_SERVICE_MINUTE),
        ]

    first = everything()
    assert all(first) and everything() == first
    store(tmp_path, f"day={day}/hour=12", message(span(1, noon)))
    everything()
    left = spark.table(STG_SPANS).where(f"day >= DATE'{day}'").collect()
    assert {int(row.span_id, 16) for row in left} == {1, 9}


def test_an_hour_of_the_generator(spark: SparkSession, tmp_path: Path) -> None:
    """Silver removes as many copies as the generator made, and gold has its latencies."""
    slot = (date(2026, 9, 28), 12)
    make_hour((str(tmp_path),), "small", slot)
    assert (tmp_path / late_name(*slot)).exists()
    raw_spans(spark, slot[0], str(tmp_path))
    found = stg_spans(spark, slot[0])
    made = read_hour((str(tmp_path),), slot).made
    assert found["duplicates_removed"] == made["duplicate_spans"] > 100
    assert found["spans"] == made["spans"]
    total = fact_service_minute(spark, slot[0])
    durations = plain_count(tmp_path)
    assert total["requests"] == sum(len(values) for values in durations.values()) > 1000
    rows = spark.table(FACT_SERVICE_MINUTE).where(f"day = DATE'{slot[0]}'").collect()
    assert len(rows) == len(durations)
    for row in rows:
        values = durations[row.service, int(row.minute.timestamp()) // 60]
        assert row.requests == len(values)
        assert row.p95_ms == pytest.approx(percentile(sorted(values), 0.95))


def test_jobs_run_in_the_order_given(monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    """One job for all days, then the next: a day needs the day after it."""

    class Session:
        """Stands in for Spark, which this test does not need."""

        def stop(self) -> None:
            """End it."""

    def job(name: str) -> Callable[..., dict[str, int]]:
        """A job that only reports."""
        return lambda _, __: {"rows": len(name)}

    monkeypatch.setattr(main, "start", Session)
    monkeypatch.setattr(main, "JOBS", {name: job(name) for name in ("one", "three")})
    main.main(["one", "three", "--day", "2026-10-31", "--days", "2"])
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [(line["job"], line["day"], line["rows"]) for line in lines] == [
        ("one", "2026-10-31", 3),
        ("one", "2026-11-01", 3),
        ("three", "2026-10-31", 5),
        ("three", "2026-11-01", 5),
    ]
