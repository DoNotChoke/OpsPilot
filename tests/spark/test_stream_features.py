"""`change_cep` and `log_templates` against the features of Spark, on the same messages (P2-07).

Flink's SQL is replaced by a few lines of Python here; tests/integration/test_flink_made_up.py runs
the real one.
"""

import json
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from random import Random
from typing import Any

import pytest
from pyspark.sql import DataFrame, SparkSession
from pyspark.sql import functions as F

from lakehouse.spark import alerts, features, reconcile_features, silver
from streaming.flink.change_cep import trouble
from streaming.flink.change_cep.trouble import Counts, Seen, Sign, step
from streaming.flink.log_templates import templates
from tests.streams import MINUTE, NOON, Came, change, log, pods, ready, request

SHOP = ("cart", "payment", "product-catalog")
CALLS = [  # how a caller names each of them
    *(("server.address", name) for name in SHOP),
    *(("upstream_cluster.name", name) for name in SHOP),
    *(("http.url", f"http://{name}:8080/a?b=1") for name in SHOP),
    ("rpc.service", "oteldemo.ProductCatalogService"),
    ("rpc.service", "oteldemo.CartService"),
    ("rpc.service", "flagd.evaluation.v2.Service"),
]
TEXTS = (
    *("order 1 placed", "order 2 placed", "is full", "", "{broken 1"),
    *('{"message": "took 12 ms", "level": "info"}', '{"level": "info"}', '{"message": {"a": 1}}'),
)
MINUTES = 90


def day(seed: int) -> list[Came]:
    """An hour and a half of a shop in which much goes wrong. Some of it comes late or twice."""
    dice, found = Random(seed), []
    bad = {(service, dice.randrange(MINUTES) // 7) for service in SHOP for _ in range(5)}
    down = {(service, dice.randrange(MINUTES)) for service in SHOP for _ in range(6)}
    for minute in range(MINUTES):
        at = NOON + minute * MINUTE
        for service in SHOP:
            share = 0.4 if (service, minute // 7) in bad else 0.02
            for number in range(dice.choice([0, 2, 5, 12])):
                when, failed = at + dice.randrange(MINUTE), dice.random() < share
                late = dice.choice([125_000, 90_000, 4000]) if dice.random() < 0.05 else 7
                how, asks = dice.choice([("", ""), *CALLS])
                stream = "/EventStream" if dice.random() < 0.05 else ""
                found.append(
                    request(
                        *(service, when, number),
                        failed=failed or bool(stream),
                        asks=asks,
                        how=how,
                        name=f"a{stream}",
                        late=late,
                    )
                )
            if dice.random() < 0.8:
                missing = any((service, minute - n) in down for n in range(3))
                found.append(pods(service, at + dice.randrange(MINUTE), 1, 0 if missing else 1))
            if dice.random() < 0.05:
                found.append(ready(f"{service}-5d4f8c7b9d-x2x4z", at + dice.randrange(MINUTE), 0))
            if dice.random() < 0.04:
                kind = dice.choice(["deploy", "config", "scale", "flag"])
                found.append(change(service, at + dice.randrange(MINUTE), kind))
            late = dice.choice([0, 0, 0, 125_000])
            found.append(log(service, at + dice.randrange(MINUTE), dice.choice(TEXTS), late))
    whole = [each for each in found if each[2] % MINUTE < MINUTE - 100]
    return found + [(topic, text, came + 90) for topic, text, came in dice.sample(whole, 60)]


def by_flink(stream: list[Came]) -> dict[str, list[tuple[Any, ...]]]:
    """What the two jobs find: beginnings of trouble, changes with trouble, and new templates."""
    signs: dict[str, dict[int, list[Sign]]] = defaultdict(lambda: defaultdict(list))
    first: dict[tuple[str, str], int] = {}
    for topic, text, came in stream:
        if topic == templates.TOPIC:
            for one in templates.read(topic, text, came)[0]:
                key = (one.service, one.template_id)
                first[key] = min(one.known_ms, first.get(key, one.known_ms))
            continue
        for sign in trouble.read(topic, text, came)[0]:
            signs[sign.service][sign.known_ms // MINUTE * MINUTE].append(sign)
    events = {service: list(_events(minutes)) for service, minutes in signs.items()}
    return {
        "began": sorted((s, at) for s, found in events.items() for what, at in found if not what),
        "blamed": sorted(
            (service, before, at)
            for service, found in events.items()
            for (was, before), (what, at) in pairwise(found)
            if was and not what and at - before <= 600_000
        ),
        "templates": sorted((service, name, at) for (service, name), at in first.items()),
    }


def _events(minutes: dict[int, list[Sign]]) -> Any:
    """Changes (true) and beginnings of trouble (false) of a service, in the order of the job."""
    seen: Seen | None = None
    for minute in sorted(minutes):
        here = minutes[minute]

        def ids(what: str, bad: bool, here: list[Sign] = here) -> int:
            """How many different requests there were."""
            return len({s.id for s in here if s.what == what and s.failed >= bad})

        def numbers(what: str, here: list[Sign] = here) -> list[float]:
            """The values of a gauge."""
            return [s.number for s in here if s.what == what and s.number is not None]

        if changed := [s.known_ms for s in here if s.what == "change"]:
            yield True, max(changed)
        counts = Counts(
            requests=ids("in", False),
            failed=ids("in", True),
            asked=ids("asked", False),
            asked_failed=ids("asked", True),
            desired=max(numbers("desired"), default=None),
            available=max(numbers("available"), default=None),
            least_ready=min(numbers("ready"), default=None),
        )
        seen, began = step(seen, minute, counts)
        yield from ((False, at) for at in began)


def by_spark(spark: SparkSession, stream: list[Came]) -> dict[str, list[tuple[Any, ...]]]:
    """The same from silver and `feat_service_window`."""
    rows = [
        (topic, text, "shop", "kafka/0", datetime.fromtimestamp(came / 1000, UTC), n)
        for n, (topic, text, came) in enumerate(stream)
    ]
    schema = "topic string, message string, source string, origin string, arrived timestamp"
    raw = spark.createDataFrame(rows, f"{schema}, offset long").cache()

    def of(topic: str) -> DataFrame:
        """The messages of a topic."""
        return raw.where(F.col("topic") == topic).drop("topic")

    tables = {
        "spans": silver.spans(of("otel.spans")),
        "logs": silver.logs(of("otel.logs")),
        "metrics": silver.metrics(of("otel.metrics")),
        "changes": silver.changes(of("change.events")),
    }
    tables["templates"] = features.first_seen(tables["logs"])
    begin = datetime.fromtimestamp(NOON / 1000, UTC)
    found = features.service_windows(tables, begin, begin + timedelta(minutes=MINUTES + 15))
    by_service = defaultdict(list)
    for row in found.orderBy("moment").collect():
        by_service[row.service].append(row)
    began, blamed = [], set()
    for service, minutes in by_service.items():
        for before, now in zip([None, *minutes], minutes, strict=False):
            at = round(now.moment.timestamp() * 1000)
            if now.in_trouble and not (before and before.in_trouble):
                began.append((service, at))
                if now.trouble_after_change and now.minutes_since_change <= features.SOON:
                    blamed.add((service, at - round(now.minutes_since_change * MINUTE), at))
    once = {(service, changed): at for service, changed, at in sorted(blamed, reverse=True)}
    return {
        "began": sorted(began),
        "blamed": sorted((service, changed, at) for (service, changed), at in once.items()),
        "templates": sorted(
            (row.service, row.template_id, round(row.first_at.timestamp() * 1000))
            for row in tables["templates"].collect()
        ),
    }


def when(ms: int) -> datetime:
    """A time in ms as a timestamp."""
    return datetime.fromtimestamp(ms / 1000, UTC)


@pytest.mark.parametrize("seed", range(3))
def test_both_find_the_same(spark: SparkSession, seed: int) -> None:
    """Each beginning of trouble, each change that is blamed, and each first template."""
    stream = day(seed)
    flink, spark_ = by_flink(stream), by_spark(spark, stream)
    assert len(flink["began"]) > 5 and flink["blamed"] and len(flink["templates"]) > 10
    for what in flink:
        assert flink[what] == spark_[what], what


def test_both_sides_have_the_same_limits() -> None:
    """They are written down twice, since Flink's image has nothing of Spark."""
    assert (trouble.FEW, trouble.SUFFIX.pattern) == (alerts.FEW, silver.SUFFIX)
    ready = {"k8s.container.ready", "k8s.deployment.desired", "k8s.deployment.available"}
    assert set(trouble.GAUGES) == ready <= set(alerts.GAUGES)
    assert json.dumps(sorted(trouble.KINDS)) == '["config", "deploy", "scale"]'


def test_the_comparison_names_what_differs(spark: SparkSession) -> None:
    """Equal numbers have no reason. A change without its trouble has one, and so has a count."""
    minute, begin = when(NOON), when(NOON + 90_000)
    logs = [("cart", when(NOON + n), "t1", "x", "shop", when(NOON + n)) for n in (0, 5, 70_000)]
    columns = "service string, time timestamp, template_id string, message string, source string"
    frame = spark.createDataFrame(logs, f"{columns}, arrived timestamp")
    told = "service string, minute timestamp, template_id string, records long, first_at timestamp"
    rows = [
        ("cart", minute, "t1", 1, None),
        ("cart", minute, "t1", 2, minute),  # told again after a start without a state
        ("cart", when(NOON + MINUTE), "t1", 2, None),
    ]
    found = reconcile_features.templates(frame, spark.createDataFrame(rows, told)).orderBy("at")
    assert [(r.stream, r.batch, r.reason) for r in found.collect()] == [
        ("2 new", "2 new", None),
        ("2", "1", "unexplained"),
    ]
    moments = [(n, 0.5 + n, n >= 3) for n in range(5)]
    windows = spark.createDataFrame(
        [("cart", when(NOON + (2 + n) * MINUTE), m, bad) for n, m, bad in moments],
        "service string, moment timestamp, minutes_since_change double,"
        " trouble_after_change boolean",
    )
    schema = "service string, changed_at timestamp, trouble_at timestamp"
    trouble_at = when(NOON + 5 * MINUTE)
    for end, stream in ((trouble_at, "no trouble"), (when(NOON + 9 * MINUTE), "trouble at")):
        both = [("cart", begin, None), ("cart", begin, trouble_at)]
        [row] = reconcile_features.changes(
            windows, spark.createDataFrame(both, schema), end
        ).collect()
        assert row.batch.startswith("trouble at") and row.stream.startswith(stream)
        assert (row.reason is None) == (row.stream == row.batch)


def test_a_whole_day_is_compared(spark: SparkSession, monkeypatch: pytest.MonkeyPatch) -> None:
    """From the tables to the counts of the job. The first minute of Flink does not count."""
    day_ = when(NOON).date()
    logs = [("cart", when(NOON + n * MINUTE), f"t{n % 7}", "x") for n in range(40)]
    frame = spark.createDataFrame(
        logs, "service string, time timestamp, template_id string, message string"
    ).withColumns({"source": F.lit("shop"), "arrived": F.col("time"), "day": F.lit(day_)})
    frame.writeTo("lake.probe.logs").create()
    told = [(s, at, t, 1, at if n < 7 else None) for n, (s, at, t, _) in enumerate(logs)]
    spark.createDataFrame(
        told,
        "service string, minute timestamp, template_id string, records long, first_at timestamp",
    ).writeTo("lake.probe.stream_template_minute").create()
    change_at = when(NOON + 90_000)
    spark.createDataFrame(
        [("cart", change_at, None), ("cart", when(NOON - MINUTE), None)],
        "service string, changed_at timestamp, trouble_at timestamp",
    ).writeTo("lake.probe.stream_change").create()
    windows = [("cart", when(NOON + 2 * MINUTE), 0.5, False, "shop", day_)]
    spark.createDataFrame(
        windows,
        "service string, moment timestamp, minutes_since_change double,"
        " trouble_after_change boolean, source string, day date",
    ).writeTo("lake.probe.windows").create()
    monkeypatch.setattr(reconcile_features, "STG_LOGS", "lake.probe.logs")
    monkeypatch.setattr(reconcile_features, "FEAT_SERVICE_WINDOW", "lake.probe.windows")
    monkeypatch.setattr(reconcile_features, "PREFIX", {"shop": "lake.probe.", "generator": "no."})
    for _ in range(2):  # a second run replaces the first
        found = reconcile_features.reconcile_features(spark, day_)
        assert found == {"template": 35, "change": 1, "unexplained": 0}
    assert spark.table(reconcile_features.RECONCILIATION).count() == 36
