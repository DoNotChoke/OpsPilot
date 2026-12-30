"""`make reconcile DAY=2026-12-28`: compare Flink with Spark, minute by minute.

A day of the shop is there already: Flink wrote it while it happened. A generated day exists only as
files, so it is sent through Kafka first and a second `red_metrics` reads it.
"""

import sys
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import date, timedelta

import httpx2

from lakehouse.submit import SubmitError as SparkError
from lakehouse.submit import pod, run
from lakehouse.trino import NotDeployed, QueryFailed, Sql, connect
from scripts.kafka_smoke import kafka
from streaming.flink import submit

TABLE = "lake.gold.red_reconciliation"
PREFIX = "replay."
REPLAYED = "lake.gold.replay_stream_service_minute"
TOPICS = ("otel.spans", "otel.spans.dlq", "features.service_window")
KEPT = ("--config", "retention.ms=-1")  # Kafka would delete messages from November at once
LIMIT = 2.0  # percent
SHOWN = 20  # single minutes in the report; the table has all


def _is_generated(sql: Sql, day: date) -> bool:
    """Whether a day was made up."""
    generated = f"source = 'generator' AND day = DATE '{day}'"
    return bool(sql(f"SELECT count(*) FROM lake.bronze.raw_spans WHERE {generated}")[0][0])


def _clean(sql: Sql) -> None:
    """Remove everything that a replay leaves behind."""
    for name in ("replay-red-metrics", "replay"):
        submit.remove(name)
    kafka("kafka-topics", "--delete", "--if-exists", "--topic", PREFIX.replace(".", "[.]") + ".*")
    sql(f"DROP TABLE IF EXISTS {REPLAYED}")


@contextmanager
def replayed(sql: Sql, day: date) -> Iterator[None]:
    """A generated day as Flink sees it, for as long as the comparison needs it."""
    _clean(sql)
    try:
        for topic in TOPICS:
            kafka("kafka-topics", "--create", "--topic", PREFIX + topic, "--partitions", "1", *KEPT)
        submit.start("replay", "replay.py", str(day), PREFIX + TOPICS[0])
        submit.wait("replay", "FINISHED")
        submit.start("replay-red-metrics", "red_metrics/job.py", PREFIX)
        submit.wait("replay-red-metrics", "RUNNING")
        _until(sql, day + timedelta(days=1))
        yield
    finally:
        _clean(sql)


def _until(sql: Sql, midnight: date, seconds: float = 600) -> None:
    """Wait until Flink has written minutes after the day."""
    end = time.monotonic() + seconds
    query = f"SELECT count(*) FROM {REPLAYED} WHERE minute >= TIMESTAMP '{midnight} 00:05:00 UTC'"
    while not sql(query)[0][0]:
        if time.monotonic() > end:
            raise submit.SubmitError(f"Flink did not reach the end of the day in {seconds:.0f} s")
        time.sleep(5)


def _differences(*names: str) -> str:
    """SQL: how far the stream is off, as a share of the batch. Too much and too little both count.

    The differences of all minutes are added without their sign, so that they cannot cancel out.
    """
    return ", ".join(
        f"100e0 * sum(abs(coalesce(stream_{n}, 0) - coalesce(batch_{n}, 0)))"
        f" / nullif(sum(coalesce(batch_{n}, 0)), 0)"
        for n in names
    )


def report(sql: Sql, day: date) -> tuple[list[str], bool]:
    """The comparison as Markdown, and whether it is good enough."""
    of_day = f"FROM {TABLE} WHERE day = DATE '{day}'"
    query = f"""SELECT coalesce(service, '**all**'), count(*), sum(stream_requests),
        sum(batch_requests), {_differences("requests", "errors", "p99_ms")},
        count_if(reason IS NULL), count_if(reason = 'late'), count_if(reason = 'unexplained'),
        sum(late) {of_day} GROUP BY GROUPING SETS ((service), ()) ORDER BY 1"""
    services = sql(query)
    if not services or not services[0][1]:
        raise QueryFailed(f"nothing to compare on {day}: Flink or Spark does not have that day")
    [[first, last]] = sql(f"SELECT min(minute), max(minute) {of_day}")
    lines = [
        f"{day}, from {first[11:16]} to {last[11:16]} UTC",
        "",
        "| Service | Minutes | Requests Flink | Requests Spark | Requests off | Errors off |"
        " p99 off | Same | Late spans | Unexplained |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for name, minutes, stream, batch, *off, same, late, unexplained, _ in services:
        shares = " | ".join("-" if share is None else f"{share:.2f}%" for share in off)
        lines.append(
            f"| {name} | {minutes} | {stream} | {batch} | {shares} | {same} | {late} |"
            f" {unexplained} |"
        )
    far = " OR ".join(
        f"abs(coalesce(stream_{n}, 0) - coalesce(batch_{n}, 0)) > {LIMIT / 100} * batch_{n}"
        for n in ("requests", "errors", "p99_ms")
    )
    singles = sql(f"""SELECT service, minute, stream_requests, batch_requests, stream_errors,
        batch_errors, stream_p99_ms, batch_p99_ms, late, reason, count(*) OVER () {of_day}
        AND reason IS NOT NULL AND ({far})
        ORDER BY reason DESC, late DESC, minute, service LIMIT {SHOWN}""")
    if singles:
        lines += [
            "",
            f"{singles[0][-1]} minutes of services are off by more than {LIMIT:.0f}%; the first"
            f" {len(singles)}, all in `{TABLE}`:",
            "",
            "| Service | Minute | Requests | Errors | p99 ms | Late spans | Reason |",
            "|---|---|---|---|---|---|---|",
        ]
    for service, minute, *numbers, late, reason, _ in singles:
        pairs = [
            " / ".join("-" if n is None else f"{n:.0f}" for n in numbers[at : at + 2])
            for at in (0, 2, 4)
        ]
        lines.append(f"| {service} | {minute[11:16]} | {' | '.join(pairs)} | {late} | {reason} |")
    total = next(row for row in services if row[0] == "**all**")
    good = all((share or 0) < LIMIT for share in total[4:7]) and total[9] == 0
    return lines, good


def reconcile(sql: Sql, day: date) -> int:
    """Bring both sides up to date, compare and report. 1 if they differ too much."""
    if _is_generated(sql, day):
        with replayed(sql, day):
            code = run(pod(["reconcile", "--day", str(day)]))
    else:
        code = run(pod(["raw_shop", "stg_spans", "reconcile", "--day", str(day)]))
    if code:
        return code
    lines, good = report(sql, day)
    print("\n".join(["", *lines, "", "good" if good else f"MORE THAN {LIMIT:.0f}% OR UNEXPLAINED"]))
    return 0 if good else 1


def main(argv: Sequence[str] | None = None) -> int:
    """Compare the day that was given."""
    [day] = sys.argv[1:] if argv is None else argv
    try:
        with connect() as sql:
            return reconcile(sql, date.fromisoformat(day))
    except (NotDeployed, QueryFailed, SparkError, submit.SubmitError, httpx2.HTTPError) as err:
        print(err, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
