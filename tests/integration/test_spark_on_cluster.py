"""One generated day from the bucket `landing` to gold on the real cluster (P2-05, P2-06)."""

import json
from collections import Counter
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from functools import partial
from typing import Any

import pytest

from generator.days import file_name
from generator.storage import Bucket, landing, unpack
from lakehouse.submit import pod, run
from lakehouse.trino import Sql, connect
from tests.integration.support import kubectl_json

pytestmark = pytest.mark.integration
DAY = date(2026, 9, 22)
AROUND = ["--day", str(DAY - timedelta(days=1)), "--days", "3"]  # clocks differ, spans come late
TABLES = {
    "silver.stg_spans": "trace_id, span_id, duration_ms, copies, origin",
    "gold.fact_service_minute": "service, minute, requests, errors, p50_ms, p95_ms, p99_ms",
}


@pytest.fixture(scope="module")
def sql() -> Iterator[Sql]:
    """Trino as admin."""
    if not kubectl_json("lakehouse", "get", "pods", "-l", "app.kubernetes.io/name=trino")["items"]:
        pytest.skip("the lakehouse is not deployed; run make up PROFILE=data")
    with connect() as found:
        yield found


@pytest.fixture(scope="module")
def injected() -> Counter[str]:
    """What the generator says it did to the spans of the day."""
    total = Counter[str]()
    with landing() as place:
        bucket = Bucket(*place)
        with ThreadPoolExecutor(8) as pool:
            names = map(partial(file_name, "defects", DAY), range(24))
            for content in pool.map(bucket.read, names):
                [counts] = unpack(content)
                total.update(json.loads(counts))
    return total


def submit(*argv: str) -> list[dict[str, Any]]:
    """Run jobs in a pod and return what each reports."""
    log: list[str] = []
    assert run(pod(argv), log.append) == 0, log[-30:]
    return [json.loads(line) for line in log if line.startswith('{"job"')]


def fingerprint(sql: Sql) -> dict[str, Any]:
    """Number of rows and a checksum of their content, for the three days."""
    days = f"day BETWEEN DATE '{DAY}' - INTERVAL '1' DAY AND DATE '{DAY}' + INTERVAL '1' DAY"
    return {
        table: sql(f"SELECT count(*), checksum(ROW({columns})) FROM lake.{table} WHERE {days}")
        for table, columns in TABLES.items()
    }


def test_a_day_reaches_gold_and_a_second_run_changes_nothing(
    sql: Sql, injected: Counter[str]
) -> None:
    """Every copy that the generator made is removed, and nothing else."""
    jobs = ["raw_spans", "stg_spans", "fact_service_minute"]
    assert len(submit(*jobs, *AROUND)) == 9
    own = f"origin LIKE 'otel.spans/day={DAY}/%' AND origin NOT LIKE '%.from-%'"
    late = " OR ".join(
        f"origin = 'otel.spans/day={DAY + timedelta(days=(h + 1) // 24)}"
        f"/hour={(h + 1) % 24:02}.from-{h:02}.jsonl.gz'"
        for h in range(24)
    )
    [[rows, spans, removed, in_late]] = sql(f"""
        SELECT count(*), count(DISTINCT (trace_id, span_id)), sum(copies - 1), count_if({late})
        FROM lake.silver.stg_spans WHERE {own} OR {late}
    """)
    assert rows == spans == injected["spans"]
    assert removed == injected["duplicate_spans"] > 1000
    # the others were late too, but came within their hour
    assert 1000 < in_late < injected["late_spans"]
    before = fingerprint(sql)
    submit(*jobs, *AROUND)
    assert fingerprint(sql) == before
