"""Contracts of the Kafka topics: registry, schemas, examples and manifests."""

import copy
import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml
from hypothesis import given
from hypothesis import strategies as st
from jsonschema import Draft202012Validator

from scripts.topics import CONTRACTS, contract, example, problems, registry

ROOT = Path(__file__).resolve().parents[1]
KAFKA = ROOT / "infra/k8s/kafka"
MIB = 1024**2
TOPICS = [name for name in registry() if "*" not in name]

Change = Callable[[dict[str, Any]], object]


def manifests(kind: str) -> list[dict[str, Any]]:
    """All Kafka resources of one kind."""
    docs = [d for path in KAFKA.glob("*.yaml") for d in yaml.safe_load_all(path.read_text())]
    return [doc for doc in docs if doc and doc["kind"] == kind]


def topic_specs() -> dict[str, dict[str, Any]]:
    """Specification of every KafkaTopic by the name of the topic."""
    return {
        t["spec"].get("topicName", t["metadata"]["name"]): t["spec"]
        for t in manifests("KafkaTopic")
    }


def test_every_topic_of_the_design_has_a_contract() -> None:
    """PROJECT 7.1 and the registry list the same topics."""
    section = (ROOT / "PROJECT.md").read_text().split("### 7.1")[1].split("### 7.2")[0]
    designed = set(re.findall(r"^\| `([^`]+)`", section, re.M))
    assert designed - {"*.dlq"} == set(registry())


def test_the_registry_points_to_valid_schemas() -> None:
    """Each schema exists and is a valid JSON schema, and no schema is left over."""
    named = {entry["schema"] for entry in registry().values()} | {"topics/dlq.schema.json"}
    assert {f"topics/{p.name}" for p in (CONTRACTS / "topics").glob("*.schema.json")} == named
    for name in named:
        Draft202012Validator.check_schema(json.loads((CONTRACTS / name).read_text()))


@pytest.mark.parametrize("topic", [*TOPICS, "itsm.public.services", "otel.spans.dlq"])
def test_examples_fit_their_contract(topic: str) -> None:
    """The example of each topic is accepted with its key."""
    key, message = example(topic)
    assert problems(topic, key, message) == []


def attributes(message: dict[str, Any], signal: str) -> list[dict[str, Any]]:
    """Resource attributes of the first resource of an OTLP message."""
    found: list[dict[str, Any]] = message[f"resource{signal}"][0]["resource"]["attributes"]
    return found


def span(message: dict[str, Any]) -> dict[str, Any]:
    """The first span of a message."""
    found: dict[str, Any] = message["resourceSpans"][0]["scopeSpans"][0]["spans"][0]
    return found


def record(message: dict[str, Any]) -> dict[str, Any]:
    """The first log record of a message."""
    found: dict[str, Any] = message["resourceLogs"][0]["scopeLogs"][0]["logRecords"][0]
    return found


def metric(message: dict[str, Any]) -> dict[str, Any]:
    """The first metric of a message."""
    found: dict[str, Any] = message["resourceMetrics"][0]["scopeMetrics"][0]["metrics"][0]
    return found


BROKEN: list[tuple[str, str, Change]] = [
    ("otel.spans", "no trace id", lambda m: span(m).pop("traceId")),
    ("otel.spans", "time as a number", lambda m: span(m).update(startTimeUnixNano=1)),
    ("otel.spans", "no service", lambda m: attributes(m, "Spans").clear()),
    (
        "otel.spans",
        "logs instead of spans",
        lambda m: m.update(resourceLogs=m.pop("resourceSpans")),
    ),
    ("otel.logs", "no service", lambda m: attributes(m, "Logs").clear()),
    (
        "otel.logs",
        "no time at all",
        lambda m: [record(m).pop(k, None) for k in list(record(m)) if "Time" in k or "time" in k],
    ),
    ("otel.metrics", "no name", lambda m: metric(m).pop("name")),
    ("otel.metrics", "no data points", lambda m: metric(m).pop("gauge")),
    (
        "k8s.events",
        "another namespace",
        lambda m: attributes(m, "Logs")[0]["value"].update(stringValue="chaos-mesh"),
    ),
    (
        "k8s.events",
        "text instead of an object",
        lambda m: record(m).update(body={"stringValue": "x"}),
    ),
    ("change.events", "unknown kind", lambda m: m.update(kind="chaos")),
    ("change.events", "a field that could carry the truth", lambda m: m.update(scenario_id="S01")),
    ("alerts", "local time", lambda m: m.update(starts_at="2026-12-25T10:00:00")),
    ("alerts", "no service", lambda m: m.pop("service")),
    ("itsm.public.services", "unknown operation", lambda m: m.update(op="x")),
    ("itsm.public.services", "created without a row", lambda m: m.update(after=None)),
    ("otel.spans.dlq", "no reason", lambda m: m.pop("reason")),
]


@pytest.mark.parametrize(
    ("topic", "why", "change"), BROKEN, ids=[f"{t}: {w}" for t, w, _ in BROKEN]
)
def test_broken_messages_are_refused(topic: str, why: str, change: Change) -> None:
    """Each defect is found, and the example itself stays as it was."""
    key, message = example(topic)
    broken = copy.deepcopy(message)
    change(broken)
    assert problems(topic, key, broken), why


@pytest.mark.parametrize("topic", ["otel.spans", "change.events", "alerts"])
def test_a_key_that_does_not_belong_to_the_message_is_refused(topic: str) -> None:
    """Keys decide the order of messages, so a wrong one is a broken contract."""
    _, message = example(topic)
    assert problems(topic, "other", message) == [f"the key is not the {registry()[topic]['key']}"]


def test_a_message_with_spans_of_two_traces_is_refused() -> None:
    """One message holds one trace, otherwise its key says only half."""
    key, message = example("otel.spans")
    spans = message["resourceSpans"][0]["scopeSpans"][0]["spans"]
    spans.append({**spans[0], "traceId": "0" * 31 + "1"})
    assert problems("otel.spans", key, message)


@given(
    st.recursive(
        st.none() | st.booleans() | st.integers() | st.text(),
        lambda v: st.lists(v) | st.dictionaries(st.text(), v),
        max_leaves=8,
    )
)
def test_any_json_gets_an_answer_and_never_an_error(message: Any) -> None:
    """Whatever arrives on a topic is reported as broken; the check itself does not crash."""
    assert all(problems(topic, "k", message) for topic in TOPICS)


def test_a_topic_without_a_contract_is_an_error() -> None:
    """Nobody writes to a topic that is not in the registry."""
    with pytest.raises(KeyError, match=r"other\.topic"):
        contract("other.topic")


def test_a_change_event_is_what_get_recent_changes_shows() -> None:
    """Both come from the same comparison of snapshots, so their fields agree."""
    tool = json.loads((CONTRACTS / "recent_changes.schema.json").read_text())
    event = json.loads((CONTRACTS / "topics/change.events.schema.json").read_text())
    item = tool["properties"]["changes"]["items"]
    assert (event["properties"], event["required"]) == (item["properties"], item["required"])


def test_the_manifests_create_every_topic_and_its_dead_letter_topic() -> None:
    """Topics are never created by accident, so each one needs a KafkaTopic."""
    expected = set(TOPICS) | {entry["dlq"] for entry in registry().values()}
    assert set(topic_specs()) == expected
    assert len(manifests("KafkaTopic")) == len(expected)
    names = [doc["metadata"]["name"] for doc in manifests("KafkaTopic")]
    assert [name for name in names if not re.fullmatch(r"[a-z0-9.-]+", name)] == []  # Kubernetes
    [kafka] = manifests("Kafka")
    assert kafka["spec"]["kafka"]["config"]["auto.create.topics.enable"] is False


def test_all_topics_together_fit_on_the_volume() -> None:
    """Retention counts closed segments, so each partition can hold one more than its limit."""
    used = sum(
        spec["partitions"] * (spec["config"]["retention.bytes"] + spec["config"]["segment.bytes"])
        for spec in topic_specs().values()
    )
    [pool] = manifests("KafkaNodePool")
    [volume] = pool["spec"]["storage"]["volumes"]
    assert used + 1024 * MIB <= int(volume["size"].removesuffix("Gi")) * 1024 * MIB


def test_one_broker_needs_no_second_replica() -> None:
    """With one broker, any factor above 1 would block writes."""
    [kafka] = manifests("Kafka")
    config = kafka["spec"]["kafka"]["config"]
    factors = {
        k: v for k, v in config.items() if k.endswith(("replication.factor", "min.isr", "replicas"))
    }
    assert set(factors.values()) == {1}
    assert {spec["replicas"] for spec in topic_specs().values()} == {1}


def test_every_pod_of_kafka_has_a_memory_limit() -> None:
    """The broker and the topic operator say what they need."""
    [kafka] = manifests("Kafka")
    [pool] = manifests("KafkaNodePool")
    for part in (pool["spec"], kafka["spec"]["entityOperator"]["topicOperator"]):
        assert part["resources"]["requests"]["memory"]
        assert part["resources"]["limits"]["memory"]


def test_deleting_the_profile_cannot_hang_on_a_topic() -> None:
    """Finalizers would wait for an operator that ArgoCD removes at the same time."""
    [kafka] = manifests("Kafka")
    env = kafka["spec"]["entityOperator"]["template"]["topicOperatorContainer"]["env"]
    assert {"name": "STRIMZI_USE_FINALIZERS", "value": "false"} in env


def test_kafka_has_the_pinned_version() -> None:
    """versions.md, the chart and the manifest name the same releases."""
    versions = (ROOT / "versions.md").read_text()
    [kafka] = manifests("Kafka")
    values = yaml.safe_load((ROOT / "infra/argocd/apps/values.yaml").read_text())
    chart = {c["name"]: c for c in values["components"]["data"]}["strimzi"]["version"]
    assert f"strimzi/kafka:{chart}-kafka-{kafka['spec']['kafka']['version']}`" in versions
