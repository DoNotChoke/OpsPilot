"""Logs, metrics, events and changes, from files and from Kafka (P2-05)."""

import json
from collections import Counter
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator
from pyspark.sql import DataFrame, SparkSession

from generator.config import load_config
from generator.days import file_name, make_hour, read_hour
from generator.incidents import plan
from generator.storage import unpack
from lakehouse.spark import silver
from lakehouse.spark.bronze import COLUMNS, RAW, raw, records, starts, stored
from lakehouse.spark.session import ensure
from lakehouse.spark.silver import CAME, STAGES, stage
from scripts.topics import example
from services.common.contracts import CONTRACTS, problem
from services.common.templates import template_id
from services.opsdata_mcp.backends import loki

NOON = datetime(2026, 12, 1, 12, tzinfo=UTC)
KAFKA = "value binary, topic string, partition int, offset bigint, timestamp timestamp"
RESOURCE = {"attributes": [{"key": "service.name", "value": {"stringValue": "ad"}}]}
TABLES = {stage.topic: table for table, stage in STAGES.items()}


def nanos(moment: datetime) -> str:
    """As OTLP writes a time."""
    return f"{int(moment.timestamp())}000000000"


def log(text: str | None, **fields: Any) -> dict[str, Any]:
    """A log record."""
    body = {} if text is None else {"stringValue": text}
    return {"timeUnixNano": nanos(NOON), "body": body, **fields}


def log_message(*found: dict[str, Any], **extra: Any) -> str:
    """An OTLP message with logs of one service."""
    scopes = [{"scope": {"name": "Ads"}, "logRecords": [*found], **extra}]
    return json.dumps({"resourceLogs": [{"resource": RESOURCE, "scopeLogs": scopes, **extra}]})


def from_file(spark: SparkSession, *messages: str) -> DataFrame:
    """Messages as in bronze."""
    rows = [(m, "generator", "f", NOON) for m in messages]
    return spark.createDataFrame(
        rows, "message string, source string, origin string, arrived timestamp"
    )


def from_kafka(spark: SparkSession, topic: str, *messages: str) -> DataFrame:
    """The same messages as Spark's Kafka reader gives them."""
    rows = [(m.encode(), topic, n % 3, n, NOON) for n, m in enumerate(messages)]
    return records(spark.createDataFrame(rows, KAFKA), "abc")


def as_sets(rows: DataFrame) -> list[str]:
    """Rows without where they came from, in a fixed order."""
    return sorted(str(row.asDict(recursive=True)) for row in rows.drop(*CAME).collect())


@pytest.fixture(scope="module")
def hours(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, tuple[date, int]]:
    """A generated hour in which something happens in every topic, after the change of format."""
    config = load_config()
    first = datetime.fromisoformat(f"{config.defects.json_logs_from}T00:00:00+00:00")
    moment = next(c.moment for c in plan(config).changes if c.moment > first.timestamp() * 1e9)
    start = datetime.fromtimestamp(moment // 10**9, UTC)
    slot = (start.date(), start.hour)
    folder = tmp_path_factory.mktemp("landing")
    make_hour((str(folder),), "small", slot)
    return folder, slot


@pytest.mark.parametrize("topic", RAW)
def test_a_file_and_kafka_give_the_same_rows(
    spark: SparkSession, hours: tuple[Path, tuple[date, int]], topic: str
) -> None:
    """One parser for both, so a model cannot learn the difference."""
    folder, slot = hours
    lines = unpack((folder / file_name(topic, *slot)).read_bytes())
    lines += [json.dumps(example(topic)[1])] * 2
    parse = STAGES[TABLES[topic]].rows
    one, other = parse(from_file(spark, *lines)), parse(from_kafka(spark, topic, *lines))
    assert as_sets(one) == as_sets(other) != []
    assert {problem(topic, line) for line in lines} == {None}


def test_old_and_new_logs_end_up_in_the_same_columns(spark: SparkSession) -> None:
    """The level moves from its own field into the text, and the text into JSON."""
    text = "Served 2 random ads"
    inside = {"time": "x", "level": "Warning", "message": text, "logger": "Ads"}
    new = log_message(log(json.dumps(inside)))
    old = log_message(log(text, severityNumber=13, severityText="WARN"))
    one, other = (silver.logs(from_file(spark, m)).drop(*CAME).collect() for m in (old, new))
    assert one == other
    [row] = one
    assert (row.service, row.level, row.message, row.logger) == ("ad", "warn", text, "Ads")
    assert row.template_id == template_id("Served 7 random ads")


def test_both_use_one_function_for_templates() -> None:
    """Not two that are equal today."""
    assert vars(loki)["template_id"] is vars(silver)["template_id"] is template_id


@pytest.mark.parametrize(
    ("fields", "level"),
    [
        ({"severityNumber": 17}, "error"),
        ({"severityNumber": 24, "severityText": "odd"}, "fatal"),
        ({"severityNumber": 1}, "trace"),
        ({"severityText": "Information"}, "info"),
        ({"severityText": "CRITICAL"}, "fatal"),
        ({"severityText": "err"}, "error"),
        ({"severityNumber": 0, "severityText": "notice"}, "info"),
        ({"severityText": "loud"}, "unknown"),
        ({}, "unknown"),
    ],
)
def test_levels_have_one_name(spark: SparkSession, fields: dict[str, Any], level: str) -> None:
    """The number decides, as OTLP says; names differ between languages."""
    [row] = silver.logs(from_file(spark, log_message(log("x", **fields)))).collect()
    assert row.level == level


def test_odd_logs_are_kept(spark: SparkSession) -> None:
    """No text, JSON without a message, broken JSON, no time of its own."""
    seen = {"observedTimeUnixNano": nanos(NOON), "body": {"stringValue": "late"}}
    texts = [None, '{"a": 1}', '{"message": ', "[1] x"]
    rows = silver.logs(from_file(spark, log_message(*map(log, texts), seen))).collect()
    assert [row.message for row in rows] == [*texts, "late"]
    assert rows[0].template_id is None and rows[-1].time.astimezone(UTC) == NOON


def test_a_new_optional_field_breaks_nothing(spark: SparkSession) -> None:
    """OTLP grows, and nobody asks us first."""
    plain = log_message(log("x"))
    grown = log_message(log("x", newField={"a": [1]}, flags=1), newList=[1, 2])
    assert problem("otel.logs", grown) is None
    one, other = (as_sets(silver.logs(from_file(spark, m))) for m in (plain, grown))
    assert one == other


def test_a_table_gets_columns_that_came_later(spark: SparkSession) -> None:
    """Old rows stay and have no value there."""
    ensure(spark, "lake.probe.grows", "a string, day date", "day")
    spark.sql("INSERT INTO lake.probe.grows VALUES ('x', DATE'2026-12-01')")
    for _ in range(2):
        ensure(spark, "lake.probe.grows", "a string, b map<string, bigint>, day date", "day")
    [row] = spark.table("lake.probe.grows").collect()
    assert (row.a, row.b) == ("x", None)


def test_a_message_sent_twice_counts_once(spark: SparkSession) -> None:
    """Two equal records in one message are two, since the service wrote both."""
    twice = log_message(log("x"), log("x"))
    rows = silver.logs(from_file(spark, twice, twice, twice, log_message(log("y")))).collect()
    assert Counter((row.message, row.copies) for row in rows) == {("x", 3): 2, ("y", 1): 1}


def metric(name: str, unit: str, **values: Any) -> dict[str, Any]:
    """A metric."""
    return {"name": name, "unit": unit, **values}


def test_metrics_have_a_service_and_few_units(spark: SparkSession) -> None:
    """From containers too, which do not know the name of the service."""

    def points(value: Any) -> dict[str, Any]:
        """One value."""
        key = "asInt" if isinstance(value, str) else "asDouble"
        return {"dataPoints": [{"timeUnixNano": nanos(NOON), key: value}]}

    found = [
        metric("wait", "ms", gauge=points(250.0)),
        metric("memory", "MiBy", sum=points("2")),
        metric("cpu", "s", sum={**points(1.5), "isMonotonic": True}),
        metric("seen", "{pod}", gauge=points("0")),
        metric("duration", "s", histogram={"dataPoints": [{"timeUnixNano": nanos(NOON)}]}),
    ]
    messages = [
        json.dumps(
            {
                "resourceMetrics": [
                    {
                        "resource": {
                            "attributes": [
                                {"key": k, "value": {"stringValue": v}} for k, v in labels.items()
                            ]
                        },
                        "scopeMetrics": [{"metrics": found[:count]}],
                    }
                ]
            }
        )
        for count, labels in (
            (5, {"service.name": "quote", "host.name": "quote-1"}),
            (1, {"k8s.container.name": "cart", "k8s.pod.name": "cart-6f5b6bf949-htwb8"}),
            (1, {"k8s.replicaset.name": "frontend-proxy-6f7968c74"}),
            (1, {"k8s.pod.name": "valkey-cart-6d957f8899-7vn7k"}),
            (1, {"k8s.deployment.name": "product-catalog"}),
        )
    ]
    assert {problem("otel.metrics", m) for m in messages} == {None}
    rows = silver.metrics(from_file(spark, *messages)).collect()
    mine = {r.name: (r.kind, r.value, r.unit) for r in rows if r.service == "quote"}
    assert mine == {
        "wait": ("gauge", pytest.approx(0.25), "s"),
        "memory": ("sum", 2097152, "By"),
        "cpu": ("counter", 1.5, "s"),
        "seen": ("gauge", 0, "{pod}"),
    }
    others = {(r.service, r.pod) for r in rows if r.service != "quote"}
    assert others == {
        ("cart", "cart-6f5b6bf949-htwb8"),
        ("frontend-proxy", None),
        ("valkey-cart", "valkey-cart-6d957f8899-7vn7k"),
        ("product-catalog", None),
    }


def test_an_event_says_what_happened_to_whom(spark: SparkSession) -> None:
    """The example of the contract, without a time of its own."""
    [row] = silver.events(from_file(spark, json.dumps(example("k8s.events")[1]))).collect()
    assert (row.type, row.reason, row.object_kind) == ("warning", "BackOff", "Pod")
    assert row.object == row.service == silver.SMOKE and row.time is not None


BROKEN = {
    "otel.spans": ["no json", "{}", '{"resourceSpans": []}'],
    "otel.logs": ['{"resourceLogs": [{"resource": {"attributes": []}, "scopeLogs": []}]}', "[]"],
    "otel.metrics": ['{"resourceMetrics": [{"resource": {}}]}'],
    "k8s.events": [json.dumps(example("k8s.events")[1]).replace('"shop"', '"chaos-mesh"')],
    "change.events": ['{"ts": "2026-12-01T12:00:00Z", "kind": "deploy", "target": "ad"}'],
}


@pytest.mark.parametrize("topic", RAW)
def test_both_validators_agree(topic: str) -> None:
    """The fast one is only for Spark; everything else uses jsonschema."""
    schema = json.loads((CONTRACTS / "topics" / f"{topic}.schema.json").read_text())
    slow = Draft202012Validator(schema)
    good = example(topic)[1]
    texts = [json.dumps(good), *BROKEN[topic]]
    # take away each part of the example in turn
    for cut in parts(good):
        texts.append(json.dumps(cut))
    assert len(texts) > 5
    for text in texts:
        if text != "no json":
            assert (problem(topic, text) is None) == slow.is_valid(json.loads(text)), text


def parts(value: Any) -> list[Any]:
    """The value without one of its parts, for every part at any depth."""
    found: list[Any] = []
    if isinstance(value, dict):
        for key in value:
            rest = {k: v for k, v in value.items() if k != key}
            found += [rest, *({**value, key: part} for part in parts(value[key]))]
    elif isinstance(value, list):
        for n, item in enumerate(value):
            found += [value[:n] + value[n + 1 :]]
            found += [[*value[:n], part, *value[n + 1 :]] for part in parts(item)]
    elif isinstance(value, str):
        found = ["", 7]
    return found


@pytest.mark.parametrize("topic", RAW)
def test_broken_messages_are_kept_with_the_reason(spark: SparkSession, topic: str) -> None:
    """The good ones go on; a second run does not count them twice; the smoke test is left out."""
    table, day = RAW[topic], date(2026, 12, 3)
    noon = datetime(2026, 12, 3, 12, tzinfo=UTC)
    ensure(spark, table, COLUMNS, "source, day")
    good = json.dumps(example(topic)[1])
    lines = [good, *BROKEN[topic]]
    rows = [(m.encode(), topic, 0, n, noon) for n, m in enumerate(lines)]
    records(spark.createDataFrame(rows, KAFKA), "dead").writeTo(table).append()
    for _ in range(2):
        assert stage(spark, day, TABLES[topic])["dead_letters"] == len(BROKEN[topic])
    kept = spark.table(silver.DEAD_LETTERS).where(f"topic = '{topic}' AND day = DATE'{day}'")
    found = {row.payload: row for row in kept.collect()}
    assert set(found) == set(BROKEN[topic])
    assert all(row.reason and row.origin.startswith("kafka/dead/") for row in found.values())
    assert spark.table(TABLES[topic]).where("source = 'shop'").count() == 0


def test_kafka_goes_on_where_the_table_ends(spark: SparkSession) -> None:
    """Per partition and cluster; a new cluster begins at the oldest message."""
    table = RAW["change.events"]
    ensure(spark, table, COLUMNS, "source, day")
    kept = [(0, 0), (0, 1), (0, 4), (2, 7)]
    rows = [(b"{}", "change.events", p, offset, NOON) for p, offset in kept]
    records(spark.createDataFrame(rows, KAFKA), "one").writeTo(table).append()
    last = stored(spark, "change.events", "one")
    assert last == {0: (4, 2), 2: (7, 0)}  # offsets 2 and 3 never came
    assert starts(3, last) == {"0": 5, "1": -2, "2": 8}
    assert starts(1, stored(spark, "change.events", "two")) == {"0": -2}


def test_an_hour_of_the_generator_in_every_table(
    spark: SparkSession, hours: tuple[Path, tuple[date, int]]
) -> None:
    """As many logs as were made, all in the new format, and every change and metric."""
    folder, (day, hour) = hours
    found = {}
    for topic, table in TABLES.items():
        raw(spark, day, topic, str(folder))
        found[topic] = stage(spark, day, table)
    made = read_hour((str(folder),), (day, hour)).made
    assert made["json_logs"] > 0
    assert found["otel.spans"]["duplicates_removed"] == made["duplicate_spans"]
    assert all(counts["dead_letters"] == 0 for counts in found.values())
    assert found["change.events"]["rows"] >= 1 and found["k8s.events"]["rows"] >= 1
    logs = spark.table(silver.STG_LOGS).where(f"day = DATE'{day}' AND source = 'generator'")
    # the report leaves out the access log, which stays as it was
    assert logs.where("service <> 'frontend-proxy'").count() == made["logs"]
    assert logs.where("message LIKE '{%'").count() == 0
    levels = {row.level for row in logs.select("level").distinct().collect()}
    assert levels <= {"info", "warn", "error", "unknown"} and "info" in levels
    metrics = spark.table(silver.STG_METRICS).where(f"day = DATE'{day}'")
    nameless = metrics.where("service IS NULL").select("name").distinct().collect()
    assert [row.name for row in nameless] == ["kafka.consumer_group.lag"]  # has a group instead
