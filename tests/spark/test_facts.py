"""Calls, edges, deployments, alerts and incidents with a local Spark (P2-06)."""

import re
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml
from hypothesis import given, settings
from hypothesis import strategies as st
from pyspark.sql import Row, SparkSession

from generator.days import PROFILE, make_hour
from generator.profile import Profile
from lakehouse.spark import alerts as job
from lakehouse.spark import main
from lakehouse.spark.alerts import FACT_ALERT, FACT_INCIDENT, RULES, firing, incidents, signals
from lakehouse.spark.bronze import RAW, raw
from lakehouse.spark.calls import (
    CALLS,
    EDGES,
    SERVICE_DEPENDENCY_EDGE,
    STG_CALLS,
    calls,
    edges,
    service_dependency_edge,
    stg_calls,
)
from lakehouse.spark.features import FEAT_SERVICE_WINDOW
from lakehouse.spark.gold import deployments
from lakehouse.spark.session import SCALE, ensure
from lakehouse.spark.silver import STAGES, STG_METRICS, STG_SPANS, stage
from services.alert_bridge.grouping import Alert

ROOT = Path(__file__).resolve().parents[2]
NOON = datetime(2026, 10, 1, 12, tzinfo=UTC)
SPAN = """trace_id string, span_id string, parent_span_id string, service string, kind string,
    start_time timestamp, duration_ms double, status string, attributes map<string, string>,
    source string, arrived timestamp"""
CALL = """trace_id string, caller string, service string, time timestamp, duration_ms double,
    failed boolean, source string"""
VALUE = "service string, name string, time timestamp, value double"
LIMITS = {
    "ShopRequestErrors": ["0.05"],
    "ShopRequestsSlow": ["200", "3"],
    "ShopRequestsMissing": ["0.4"],
    "ShopPodsUnavailable": ["0"],
    "ShopContainerRestarted": ["0"],
    "ShopCpuSaturated": ["0.8"],
    "ShopMemorySaturated": ["0.95", "0.7", "1.5"],
}
DATABASES = {"valkey-cart", "astronomy-db"}  # have no spans of their own


def client(number: int, caller: str, status: str = "ok", **attributes: str) -> tuple[Any, ...]:
    """A span that waits for another service; `a__b` is the attribute `a.b`."""
    names = {key.replace("__", "."): value for key, value in attributes.items()}
    return ("t", str(number), None, caller, "client", NOON, 5.0, status, names, "shop", NOON)


def server(number: int, service: str, status: str = "ok") -> tuple[Any, ...]:
    """The other side of the call with this number."""
    return ("t", f"s{number}", str(number), service, "server", NOON, 3.0, status, {}, "shop", NOON)


def test_the_called_service_is_known_even_if_the_call_never_arrives(spark: SparkSession) -> None:
    """From its own span first, else from what the caller wrote down."""
    grpc = {"rpc__service": "oteldemo.ProductCatalogService", "server__address": "10.96.1.2"}
    rows = [
        *(client(1, "checkout", server__address="10.96.1.1"), server(1, "cart")),
        *(client(2, "checkout"), server(2, "payment", "error")),
        client(3, "frontend", "error", **grpc),
        client(4, "cart", server__address="valkey-cart"),
        client(5, "load-generator", "error", http__url="http://frontend-proxy:8080/api/cart"),
        client(6, "frontend-proxy", "error", upstream_cluster__name="frontend"),
        client(7, "frontend", peer__ipv4="10.96.1.3"),  # looks up a name
        client(8, "cart", server__address="10.96.1.4"),
    ]
    found = calls(spark.createDataFrame(rows, SPAN)).orderBy("span_id").collect()
    assert [(r.caller, r.service, r.failed, r.arrived) for r in found] == [
        ("checkout", "cart", False, True),
        ("checkout", "payment", True, True),  # only the other side knows about the error
        ("frontend", "product-catalog", True, False),
        ("cart", "valkey-cart", False, False),
        ("load-generator", "frontend-proxy", True, False),
        ("frontend-proxy", "frontend", True, False),
    ]


def of_profile() -> set[tuple[str, str]]:
    """Caller and called service in the traces that the generator copies."""
    profile = Profile.load(PROFILE)
    found = set()
    for shape in (shape for group in profile.groups for shape in group.shapes):
        services = [profile.spans[row[0]].service for row in shape.spans]
        kinds = [profile.spans[row[0]].fields.get("kind") for row in shape.spans]
        for n, (_, parent, _, _) in enumerate(shape.spans):
            if parent >= 0 and kinds[n] == 2 and services[n] != services[parent]:
                found.add((services[parent], services[n]))
    return found


def test_the_edges_of_an_hour_are_those_of_the_generator(
    spark: SparkSession, tmp_path: Path
) -> None:
    """No call between two services is missing, and none is made up."""
    day = date(2026, 9, 28)
    make_hour((str(tmp_path),), "small", (day, 13))
    raw(spark, day, "otel.spans", str(tmp_path))
    stage(spark, day, STG_SPANS)
    assert stg_calls(spark, day)["rows"] > 1000
    service_dependency_edge(spark, day)
    rows = spark.table(SERVICE_DEPENDENCY_EDGE).where(f"day = DATE'{day}'").collect()
    seen = {(row.caller, row.service) for row in rows}
    rare = {("checkout", "flagd")}  # about ten times a day
    assert {pair for pair in seen if pair[1] not in DATABASES} | rare == of_profile()
    assert {pair for pair in seen if pair[1] in DATABASES} == {
        ("cart", "valkey-cart"),
        ("product-catalog", "astronomy-db"),
    }


@pytest.mark.parametrize(("source", "requests"), [("shop", 4), ("generator", 40)])
def test_an_edge_counts_as_many_requests_as_the_real_shop(
    spark: SparkSession, source: str, requests: int
) -> None:
    """The generator makes a tenth of them."""
    rows = [("t", "cart", "flagd", NOON, float(n), n == 1, source) for n in range(4)]
    [found] = edges(spark.createDataFrame(rows, CALL)).collect()
    assert (found.requests, found.errors) == (requests, requests // 4)
    assert (found.p50_ms, found.minute.astimezone(UTC)) == (1.5, NOON)


def test_the_scale_is_that_of_the_generator() -> None:
    """In the tests and in the pod."""
    small = yaml.safe_load((ROOT / "generator/config.yaml").read_text())["sizes"]["small"]["scale"]
    pod = yaml.safe_load((ROOT / "lakehouse/spark/pod.yaml").read_text())
    env = {each["name"]: each["value"] for each in pod["spec"]["containers"][0]["env"]}
    assert small == float(env["GENERATOR_SCALE"]) == SCALE


def test_a_deployment_has_both_versions(spark: SparkSession) -> None:
    """A flag is no deployment, and a restart has no new version."""
    image = "ghcr.io/open-telemetry/demo:3.2.0-cart"
    rows = [
        ("cart", NOON, "deploy", f"image {image} -> {image}-r5", "generator", NOON.date()),
        ("cart", NOON, "deploy", "restarted", "generator", NOON.date()),
        ("cart", NOON, "config", "env POOL_SIZE changed", "generator", NOON.date()),
        ("cartFailure", NOON, "flag", "off -> on", "generator", NOON.date()),
    ]
    schema = "target string, time timestamp, kind string, detail string, source string, day date"
    found = deployments(spark.createDataFrame(rows, schema)).collect()
    versions = [(row.kind, row.old_version, row.new_version) for row in found]
    assert versions == [
        ("deploy", "3.2.0-cart", "3.2.0-cart-r5"),
        ("deploy", None, None),
        ("config", None, None),
    ]


class Shop:
    """Two hours of `payment` and a busy neighbour; a fault lasts from minute 90 to 100."""

    def __init__(self, spark: SparkSession, per_minute: int = 2) -> None:
        """Healthy: every call takes 5 ms and none fails."""
        self.spark = spark
        self.calls = {
            (service, minute, n): (5.0, False)
            for service, count in (("payment", per_minute), ("cart", 3))
            for minute in range(120)
            for n in range(count)
        }
        self.values: dict[str, Callable[[bool], float]] = {
            "k8s.deployment.desired": lambda _: 1,
            "k8s.deployment.available": lambda _: 1,
            "k8s.container.ready": lambda _: 1,
            "container.memory.working_set": lambda _: 60,
            "k8s.container.memory_limit": lambda _: 100,
            "container.cpu.usage": lambda _: 0.1,
        }

    def during(self, change: Callable[[int], tuple[float, bool] | None]) -> None:
        """Change or drop the calls of the fault, by their number in the minute."""
        for minute in range(90, 100):
            for key in [k for k in self.calls if k[:2] == ("payment", minute)]:
                if after := change(key[2]):
                    self.calls[key] = after
                else:
                    del self.calls[key]

    def alerts(self) -> list[tuple[str, str, int, int]]:
        """Name, service, and in which minutes an alert starts and ends."""

        def at(minute: int) -> datetime:
            """A minute as a time."""
            return NOON + timedelta(minutes=minute)

        rows = [
            (f"{m}/{n}", "x", s, at(m), ms, bad, "generator")
            for (s, m, n), (ms, bad) in self.calls.items()
        ]
        values = [
            ("payment", name, at(minute), float(value(90 <= minute < 100)))
            for name, value in self.values.items()
            for minute in range(120)
        ]
        found = signals(
            self.spark.createDataFrame(rows, CALL),
            self.spark.createDataFrame(values, VALUE),
            *(NOON, at(120)),
        )

        def back(moment: datetime) -> int:
            """A time as a minute."""
            return round((moment.astimezone(UTC) - NOON).total_seconds()) // 60

        return [
            (r.name, r.service, back(r.starts_at), back(r.ends_at))
            for r in firing(found).orderBy("starts_at", "name").collect()
        ]


def test_a_healthy_shop_has_no_alerts(spark: SparkSession) -> None:
    """Also from the first minute on, when nothing is known about the usual values."""
    assert Shop(spark).alerts() == []


def test_failing_calls_raise_an_alert_that_ends(spark: SparkSession) -> None:
    """A minute after there are two of them, until fewer are left of the last five minutes."""
    shop = Shop(spark)
    shop.during(lambda n: (5.0, n == 0))
    assert shop.alerts() == [("ShopRequestErrors", "payment", 93, 104)]


def test_one_bad_call_is_no_incident(spark: SparkSession) -> None:
    """It would be a tenth of all calls in five minutes."""
    shop = Shop(spark)
    shop.calls["payment", 95, 0] = (9000.0, True)
    assert shop.alerts() == []


def test_slow_calls_raise_an_alert(spark: SparkSession) -> None:
    """Not if they are always that slow."""
    shop = Shop(spark)
    shop.during(lambda _: (700.0, False))
    assert [alert[:3] for alert in shop.alerts()] == [("ShopRequestsSlow", "payment", 92)]
    always = Shop(spark)
    always.calls = {key: (700.0, False) for key in always.calls}
    late = [alert for alert in always.alerts() if alert[2] > 10]
    assert late == []


def test_missing_calls_raise_an_alert_only_for_a_busy_service(spark: SparkSession) -> None:
    """With two calls a minute, a quiet minute is chance."""
    for count, expected in ((2, []), (10, ["ShopRequestsMissing"])):
        shop = Shop(spark, count)
        shop.during(lambda _: None)
        assert [alert[0] for alert in shop.alerts()] == expected


@pytest.mark.parametrize(
    ("metric", "value", "alert"),
    [
        ("k8s.deployment.available", 0, "ShopPodsUnavailable"),
        ("k8s.container.ready", 0, "ShopPodsUnavailable"),
        ("container.memory.working_set", 97, "ShopMemorySaturated"),
        ("container.memory.working_set", 93, "ShopMemorySaturated"),  # 1.5 times the usual
        ("container.memory.working_set", 85, None),
        ("container.cpu.usage", 0.95, None),  # payment has no limit
    ],
)
def test_a_gauge_raises_its_alert(
    spark: SparkSession, metric: str, value: float, alert: str | None
) -> None:
    """In the second minute, and for as long as it lasts."""
    shop = Shop(spark)
    normal = shop.values[metric](False)
    shop.values[metric] = lambda fault: value if fault else normal
    assert shop.alerts() == ([(alert, "payment", 92, 101)] if alert else [])


def test_a_restart_raises_an_alert_at_once(spark: SparkSession) -> None:
    """And it is over after three minutes."""
    shop = Shop(spark)
    restarts = iter([2] * 90 + [3] * 30)
    shop.values["k8s.container.restarts"] = lambda _: next(restarts)
    assert shop.alerts() == [("ShopContainerRestarted", "payment", 91, 93)]


def test_the_rules_are_those_of_prometheus() -> None:
    """Same names, severities and thresholds; only the time and the few requests differ."""
    text = (ROOT / "observability/rules/shop.yaml").read_text()
    rules = [r for g in yaml.safe_load(text)["spec"]["groups"] for r in g["rules"] if "alert" in r]
    assert {rule["alert"] for rule in rules} == set(RULES)
    for rule in rules:
        mine = RULES[rule["alert"]]
        assert mine.severity == rule["labels"]["severity"] and mine.holds == ("for" in rule)
        for limit in LIMITS[rule["alert"]]:
            for text in (rule["expr"], mine.condition):
                assert re.search(rf"(?<![\d.]){re.escape(limit)}(?![\d.])", text), (limit, text)


def alert(
    service: str, start: int, end: int | None, severity: str = "warning"
) -> tuple[datetime, Alert]:
    """An alert between two minutes, known at once."""
    until = None if end is None else NOON + timedelta(minutes=end)
    begin = NOON + timedelta(minutes=start)
    return begin, Alert("Slow", service, severity, "", begin, until)


def test_alerts_of_a_caller_belong_to_the_incident() -> None:
    """At the same time; the same service half an hour later is another one."""
    found = incidents(
        "shop",
        [
            alert("checkout", 1, 5),
            alert("payment", 0, 6, "critical"),
            alert("ad", 1, 3),
            alert("payment", 36, 40),
        ],
        {("checkout", "payment")},
    )
    rows = {row.incident_id: row for row in found}
    assert set(rows) == {
        "shop-20261001T120000-payment",
        "shop-20261001T120100-ad",
        "shop-20261001T123600-payment",
    }
    first = rows["shop-20261001T120000-payment"]
    assert (first.severity, first.services) == ("critical", ["checkout", "payment"])
    assert first.ended_at == NOON + timedelta(minutes=6)


def test_an_incident_takes_no_alerts_after_half_an_hour() -> None:
    """Else an alert that nobody saw end would swallow the rest."""
    found = incidents("shop", [alert("ad", 0, None), alert("ad", 60, 65)], set())
    assert [row.ended_at for row in sorted(found, key=lambda row: row.opened_at)] == [
        None,
        NOON + timedelta(minutes=65),
    ]


@settings(max_examples=60)
@given(
    data=st.data(),
    wanted=st.lists(
        st.tuples(st.sampled_from("abc"), st.integers(0, 60), st.integers(1, 20)),
        max_size=9,
        unique_by=lambda each: each[:2],
    ),
)
def test_every_alert_is_in_one_incident(
    data: st.DataObject, wanted: list[tuple[str, int, int]]
) -> None:
    """Whatever the order in which they come."""
    alerts = [alert(service, start, start + long) for service, start, long in wanted]
    pairs = {("a", "b")}
    found = incidents("shop", alerts, pairs)
    listed = [(service, at) for row in found for _, service, at in row.alerts]
    assert sorted(listed) == sorted((a.service, a.starts_at) for _, a in alerts)
    mixed = incidents("shop", data.draw(st.permutations(alerts)), pairs)
    assert sorted(mixed, key=str) == sorted(found, key=str)
    assert len({row.incident_id for row in found}) == len(found)


def test_no_column_in_gold_or_the_features_comes_from_the_truth(
    spark: SparkSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """These jobs read only tables of silver and later, and raw alerts. Follow them down."""
    day = date(2026, 9, 28)
    make_hour((str(tmp_path),), "small", (day, 20))
    for topic, table in RAW.items():
        raw(spark, day, topic, str(tmp_path))
        stage(spark, day, table.replace("bronze.raw", "silver.stg"))
    read: set[str] = set()
    original = SparkSession.table

    def table_of(self: SparkSession, name: str) -> Any:
        """Remember which tables a job reads."""
        read.add(name)
        return original(self, name)

    monkeypatch.setattr(SparkSession, "table", table_of)
    stg_calls(spark, day)
    for each in (*main.GOLD.values(), main.SILVER["log_templates"], *main.FEATURES.values()):
        each(spark, day)
    allowed = {f"lake.silver.{name}" for name in main.SILVER}
    allowed |= {f"lake.gold.{name}" for name in main.GOLD}
    allowed |= {f"lake.features.{name}" for name in main.FEATURES}
    assert read <= allowed and {STG_CALLS, STG_METRICS, FACT_ALERT} <= read
    words = {"injection_id", "scenario_id", "target_service", "fault_type", "params", "is_cause"}
    for name in sorted(allowed):
        if not name.endswith("dim_service"):  # not made here
            assert not words & set(original(spark, name).columns)
    assert original(spark, FEAT_SERVICE_WINDOW).count() > 13 * 200
    for path in (ROOT / "lakehouse/spark").glob("*.py"):
        assert not re.search(r"\btruth\.|fault_injections", path.read_text()), path


def test_the_alerts_of_the_shop_reach_gold(
    spark: SparkSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the time at which alert-bridge knew, and its own incident for comparing."""
    day = date(2026, 12, 25)
    start = datetime(2026, 12, 25, 6, 13, tzinfo=UTC)
    known = start + timedelta(seconds=30)
    row = ("f", "ShopRequestsSlow", "payment", "warning", "slow", "inc-1", start, None, known)
    names = ["fingerprint", "name", "service", "severity", "summary", "incident_id"]
    schema = ", ".join([f"{name} string" for name in names])
    schema += ", starts_at timestamp, ends_at timestamp, received_at timestamp"
    monkeypatch.setattr(job, "RAW_ALERTS", "lake.bronze.raw_alerts_probe")
    spark.sql("CREATE NAMESPACE IF NOT EXISTS lake.bronze")
    spark.createDataFrame([row], schema).writeTo(job.RAW_ALERTS).createOrReplace()
    ensure(spark, STG_CALLS, CALLS, "day")
    ensure(spark, STG_METRICS, STAGES[STG_METRICS].columns, "day")
    ensure(spark, SERVICE_DEPENDENCY_EDGE, EDGES, "day")
    assert job.fact_alert(spark, day) == {"rows": 1}
    [found] = spark.table(FACT_ALERT).where(f"day = DATE'{day}'").collect()
    assert (found.bridge_incident, found.source, found.ends_at) == ("inc-1", "shop", None)
    assert found.known_at.astimezone(UTC) == known
    job.fact_incident(spark, day)
    rows: list[Row] = spark.table(FACT_INCIDENT).where("source = 'shop'").collect()
    assert [(row.first_service, row.ended_at) for row in rows] == [("payment", None)]
