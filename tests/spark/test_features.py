"""Features: what they count, and that none of them looks into the future (P2-06)."""

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from random import Random
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from pyspark.sql import DataFrame, Row, SparkSession

from lakehouse.spark.calls import calls
from lakehouse.spark.features import (
    CONTRACTS,
    candidates,
    columns,
    features,
    first_seen,
    service_windows,
)

ROOT = Path(__file__).resolve().parents[2]
NOON = datetime(2026, 10, 1, 12, tzinfo=UTC)
SPAN = """trace_id string, span_id string, parent_span_id string, service string, name string,
    kind string,
    start_time timestamp, duration_ms double, status string, attributes map<string, string>,
    source string, arrived timestamp"""
LOG = """service string, time timestamp, level string, template_id string, message string,
    source string, arrived timestamp"""
VALUE = """service string, name string, time timestamp, value double, source string,
    arrived timestamp"""
CHANGE = "target string, time timestamp, kind string, source string, arrived timestamp"
SCHEMAS = {"spans": SPAN, "logs": LOG, "metrics": VALUE, "changes": CHANGE}
Rows = dict[str, list[tuple[Any, ...]]]


def at(minutes: float) -> datetime:
    """A time after noon, or before it."""
    return NOON + timedelta(minutes=minutes)


def empty() -> Rows:
    """No records of any kind."""
    return {name: [] for name in SCHEMAS}


def span(
    minutes: float,
    service: str = "cart",
    status: str = "ok",
    *,
    kind: str = "server",
    ms: float = 10.0,
    late: float = 0,
    names: str = "",
    source: str = "shop",
    does: str = "charge",
) -> tuple[Any, ...]:
    """A span that starts so long after noon and arrives as it ends, or so many minutes later."""
    start = at(minutes)
    came = start + timedelta(milliseconds=ms, minutes=late)
    attributes = {"server.address": names} if names else {}
    return ("t", "s", None, service, does, kind, start, ms, status, attributes, source, came)


def frames(spark: SparkSession, rows: Rows, known_before: datetime | None = None) -> Any:
    """Tables of these records, or only of those that had arrived by then."""
    found: dict[str, DataFrame] = {}
    for name, schema in SCHEMAS.items():
        there = [row for row in rows[name] if known_before is None or row[-1] < known_before]
        found[name] = spark.createDataFrame(there, schema)
    return found | {"templates": first_seen(found["logs"])}


def windows(spark: SparkSession, rows: Rows, first: float, end: float) -> dict[Any, Row]:
    """Features by service and minutes after noon."""
    found = service_windows(frames(spark, rows), at(first), at(end)).collect()
    return {(r.service, (r.moment.astimezone(UTC) - NOON).total_seconds() / 60): r for r in found}


def test_requests_count_in_the_minutes_after_they_are_known(spark: SparkSession) -> None:
    """Per window, compared with the hour before it; late ones count nowhere."""
    rows = empty()
    rows["spans"] = [span(-m - 0.5, ms=100.0) for m in range(5, 65)]  # one a minute before
    rows["spans"] += [span(-0.5, status="error", ms=float(n)) for n in range(1, 11)]
    rows["spans"] += [span(-3, status="error", late=2.5)]
    found = windows(spark, rows, 0, 7)
    now = found["cart", 0]
    assert (now.requests_per_min_5m, now.requests_change_5m) == (2.0, 2.0)
    assert (now.error_ratio_5m, now.p95_ms_5m, now.p95_change_5m) == (1.0, 10.0, 0.1)
    assert now.error_ratio_15m == 0.5
    assert now.requests_change_60m is None  # only five in the hour before that window
    gone = found["cart", 6]
    assert (gone.requests_per_min_5m, gone.error_ratio_5m, gone.p95_ms_5m) == (0.0, None, None)


def test_a_service_that_is_down_is_seen_by_its_callers(spark: SparkSession) -> None:
    """Databases never have spans of their own."""
    rows = empty()
    rows["spans"] = [
        span(-1, "checkout", "error", kind="client", names="cart"),
        span(-1, "checkout", kind="client", names="cart"),
        span(-1, "cart", kind="client", names="valkey-cart"),
    ]
    found = windows(spark, rows, 0, 1)
    assert found["checkout", 0].out_error_ratio_5m == found["cart", 0].asked_error_ratio_5m == 0.5
    assert found["valkey-cart", 0].asked_error_ratio_5m == 0
    assert found["valkey-cart", 0].requests_per_min_5m is None
    assert found["checkout", 0].asked_error_ratio_5m is None
    assert not found["cart", 0].in_trouble  # a single error is none
    rows["spans"] *= 2
    assert windows(spark, rows, 0, 1)["cart", 0].in_trouble


def test_a_connection_that_stays_open_is_no_request(spark: SparkSession) -> None:
    """It ends with an error every ten minutes, and so nobody is in trouble."""
    does, rpc = "flagd.evaluation.v2.Service/EventStream", "flagd.evaluation.v2.Service"
    rows = empty()
    rows["spans"] = [span(-1, "flagd", "error", does=does)] * 3 + [span(-1, "flagd")]
    call = span(-1, "cart", "error", kind="client")
    rows["spans"].append((*call[:9], {"rpc.service": rpc}, *call[10:]))  # names no service
    found = windows(spark, rows, 0, 1)
    assert {service for service, _ in found} == {"flagd", "cart"}
    assert found["flagd", 0].error_ratio_5m == 0 and not found["flagd", 0].in_trouble


def test_the_generator_counts_as_the_whole_shop(spark: SparkSession) -> None:
    """It makes a tenth of the requests, and both sources stay apart."""
    rows = empty()
    rows["spans"] = [span(-1, source=source) for source in ("shop", "generator")]
    found = service_windows(frames(spark, rows), at(0), at(1)).collect()
    assert {row.source: row.requests_per_min_5m for row in found} == {"shop": 0.2, "generator": 2.0}


def log(minutes: float, template: str, level: str = "info") -> tuple[Any, ...]:
    """A log of cart."""
    return ("cart", at(minutes), level, template, template, "shop", at(minutes))


def test_a_template_is_new_only_once(spark: SparkSession) -> None:
    """And not on the first day of a service, when everything is new."""
    rows = empty()
    rows["logs"] = [log(-1441, "a"), log(-3, "b", "error"), log(-2, "a"), log(4, "b")]
    found = windows(spark, rows, -2, 6)
    assert found["cart", 0].new_templates_5m == 1 and found["cart", 0].error_logs_per_min_5m == 0.2
    assert found["cart", 5].new_templates_5m == 0 and found["cart", 5].new_templates_15m == 1
    rows["logs"] = rows["logs"][1:]
    assert windows(spark, rows, 0, 1)["cart", 0].new_templates_5m is None


def value(minutes: float, name: str, number: float) -> tuple[Any, ...]:
    """A number of Kubernetes about cart."""
    return ("cart", name, at(minutes), number, "shop", at(minutes))


def test_the_numbers_of_kubernetes(spark: SparkSession) -> None:
    """The worst of pods and memory, the average of the CPU, and how many restarts."""
    rows = empty()
    for minute in range(-65, 0):
        rows["metrics"] += [
            value(minute, "container.cpu.usage", 0.4 if minute >= -5 else 0.1),
            value(minute, "container.memory.working_set", 80.0 if minute == -2 else 20.0),
            value(minute, "k8s.container.memory_limit", 100.0),
            value(minute, "k8s.container.restarts", 3.0 if minute >= -4 else 1.0),
            value(minute, "k8s.container.ready", 0.0 if minute == -1 else 1.0),
        ]
    row = windows(spark, rows, 0, 1)["cart", 0]
    assert (row.cpu_cores_5m, row.cpu_change_5m) == pytest.approx((0.4, 4.0))
    assert (row.memory_share_5m, row.restarts_5m, row.pods_unready_5m) == (0.8, 2.0, 1.0)
    assert not row.in_trouble  # only for one minute, as during any change


def test_trouble_is_blamed_on_a_change_shortly_before_it(spark: SparkSession) -> None:
    """Not on one that came later, such as the change that repairs it."""
    rows = empty()
    rows["changes"] = [("cart", at(minute), "deploy", "shop", at(minute)) for minute in (0, 30)]
    rows["spans"] = [span(m + 0.5, status="error" if 5 <= m < 32 else "ok") for m in range(60)]
    found = windows(spark, rows, 0, 60)
    assert found["cart", 1].minutes_since_change == 1 and found["cart", 29].trouble_after_change
    assert not found["cart", 6].in_trouble and not found["cart", 6].trouble_after_change
    assert found["cart", 7].in_trouble and found["cart", 7].trouble_after_change
    assert found["cart", 32].in_trouble and not found["cart", 32].trouble_after_change
    assert found["cart", 32].minutes_since_change == 2
    rows["changes"] = [("cart", at(-60 * 12 - 1), "deploy", "shop", at(-60 * 12 - 1))]
    old = windows(spark, rows, 1, 2)["cart", 1]
    assert old.minutes_since_change is None and old.trouble_after_change is None


def made_up(rng: Random) -> Rows:
    """Records of a few services around noon, some of them very late."""
    rows = empty()

    def when() -> tuple[datetime, datetime]:
        """A time, and when it arrives."""
        start = at(rng.uniform(-150, 30))
        return start, start + timedelta(minutes=rng.choice((0, 0, 0.1, 1.5, 4, 50)))

    for service in ("cart", "ad", "email"):
        for _ in range(150):
            start, came = when()
            kind, status = rng.choice(("server", "client")), rng.choice(("ok", "ok", "error"))
            names = {"server.address": rng.choice(("cart", "ad", "valkey-cart"))}
            ms = rng.choice((5.0, 900.0, 90000.0))
            rows["spans"].append(
                ("t", "s", None, service, "charge", kind, start, ms, status, names, "shop", came)
            )
        for _ in range(60):
            start, came = when()
            template, level = rng.choice("abcdefgh"), rng.choice(("info", "error"))
            rows["logs"].append((service, start, level, template, template, "shop", came))
            start, came = when()
            name = rng.choice(("container.cpu.usage", "k8s.container.ready"))
            rows["metrics"].append((service, name, start, float(rng.random() < 0.8), "shop", came))
        rows["logs"].append((service, at(-2000), "info", "a", "a", "shop", at(-2000)))
        for _ in range(3):
            start, came = when()
            rows["changes"].append((service, start, "deploy", "shop", came))
    return rows


@settings(
    max_examples=4, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(seed=st.integers(0, 2**32), cut=st.integers(-20, 25))
def test_later_data_changes_no_feature(spark: SparkSession, seed: int, cut: int) -> None:
    """The rows up to a moment are the same whether or not the rest has arrived yet."""
    rows, begin, end = made_up(Random(seed)), at(-30), at(cut)
    whole, then = (
        service_windows(frames(spark, rows, until), begin, at(30)).where(f"moment <= '{end}'")
        for until in (None, end)
    )
    seen = sorted(map(str, then.collect()))
    assert seen == sorted(map(str, whole.collect())) and len(seen) >= 3 * (cut + 30)


CALL = """trace_id string, caller string, service string, time timestamp, duration_ms double,
    failed boolean, source string, known_at timestamp, known_failed boolean"""
INCIDENT = """incident_id string, source string, day date,
    alerts array<struct<name: string, service: string, starts_at: timestamp>>"""
ALERT = """source string, name string, service string, starts_at timestamp, severity string,
    known_at timestamp"""


def suspects(spark: SparkSession, alerts: list[tuple[str, float]]) -> dict[str, Row]:
    """The suspects of an incident with these alerts, where frontend calls checkout calls others."""
    pairs = [("load-generator", "frontend"), ("frontend", "checkout"), ("frontend", "ad")]
    pairs += [("checkout", "payment"), ("payment", "flagd")]
    made = [("t", *pair, at(-9), 1.0, False, "shop", at(-9), False) for pair in pairs]
    made += [("t", "email", "checkout", at(3), 1.0, False, "shop", at(3), False)]  # later
    named = [("Slow", service, at(start)) for service, start in alerts]
    found = candidates(
        spark.createDataFrame([("i", "shop", NOON.date(), named)], INCIDENT),
        spark.createDataFrame([("shop", *a, "critical", a[2]) for a in named], ALERT),
        spark.createDataFrame(made, CALL),
    )
    return {row.service: row for row in found.collect()}


def test_suspects_have_an_alert_or_a_neighbour_with_one(spark: SparkSession) -> None:
    """Two minutes after the first alert; what comes later changes nothing."""
    known = [("checkout", 0.0), ("frontend", 1.5)]
    found = suspects(spark, known)
    assert set(found) == {"checkout", "frontend", "ad", "payment"}
    assert {row.moment.astimezone(UTC) for row in found.values()} == {at(2)}
    assert (found["checkout"].alert_rank, found["frontend"].alert_rank) == (1, 2)
    assert (found["ad"].alerts, found["ad"].alert_rank, found["ad"].callers_alerted) == (0, None, 1)
    assert (found["checkout"].callees, found["checkout"].callees_alerted) == (1, 0)
    assert suspects(spark, [*known, ("payment", 2.0), ("checkout", 9.0)]) == found


def test_a_call_is_judged_by_what_was_there(spark: SparkSession) -> None:
    """An error that only a late span knows counts in `failed`, not in `known_failed`."""
    names = {"server.address": "cart"}
    rows = []
    for trace, came in (("soon", at(1)), ("late", at(9))):
        rows += [
            (
                trace,
                "1",
                None,
                "checkout",
                "charge",
                "client",
                NOON,
                5.0,
                "ok",
                names,
                "shop",
                at(1),
            ),
            (trace, "2", "1", "cart", "charge", "server", NOON, 3.0, "error", {}, "shop", came),
        ]
    found = calls(spark.createDataFrame(rows, SPAN)).orderBy("trace_id").collect()
    assert [(r.failed, r.known_failed) for r in found] == [(True, False), (True, True)]
    assert {r.known_at.astimezone(UTC) for r in found} == {at(1)}


@pytest.mark.parametrize("path", sorted(CONTRACTS.glob("*.json")), ids=lambda path: path.stem)
def test_every_feature_is_described(path: Path) -> None:
    """Formula, unit and the meaning of NULL, in the contract and in the document."""
    found = json.loads(path.read_text())
    text = (ROOT / "docs/features.md").read_text()
    for each in found["features"]:
        assert each["formula"] and each["unit"] and each["empty"]
        shown = f"| `{each['name']}` | {each['formula']} | {each['unit']} | {each['empty']} |"
        assert shown in text, shown


def test_the_tables_have_the_columns_of_the_contracts() -> None:
    """One per window, and the suspects have those of their service as well."""
    service, candidate = features("feat_service_window"), features("feat_incident_candidate")
    assert "error_ratio_15m" in service and "in_trouble" in service and len(service) == 45
    assert service.items() <= candidate.items() and len(candidate) == 52
    assert columns("feat_service_window").startswith("service string, moment timestamp")
    assert date(2026, 10, 1) == NOON.date()
