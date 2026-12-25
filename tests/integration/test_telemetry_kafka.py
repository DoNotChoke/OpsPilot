"""What the collector writes to Kafka while a data profile is up (P2-02)."""

import json
import subprocess
import time
import uuid
from collections import defaultdict
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest

from scripts.kafka_smoke import kafka
from scripts.topics import problems
from tests.integration.support import KUBECTL, kubectl_json, port_forward, prom

pytestmark = pytest.mark.integration

COUNTS = {"otel.spans": 200, "otel.logs": 60, "otel.metrics": 150}
Message = tuple[str, dict[str, Any]]


def arriving(topic: str, count: int, wait_ms: int = 40000) -> list[Message]:
    """The next messages of a topic with their keys."""
    limits = ["--max-messages", str(count), "--timeout-ms", str(wait_ms)]
    options = ["--formatter-property", "print.key=true"]
    lines = kafka("kafka-console-consumer", "--topic", topic, *options, *limits).splitlines()
    pairs = [line.partition("\t{") for line in lines]  # a key can be any bytes, also a line break
    return [(key, json.loads("{" + value)) for key, _, value in pairs if value]


def attributes(found: list[dict[str, Any]]) -> dict[str, Any]:
    """OTLP attributes as a dict."""
    return {a["key"]: next(iter(a["value"].values()), None) for a in found}


@pytest.fixture(scope="module")
def messages() -> dict[str, list[Message]]:
    """Real messages of the shop, from all three topics at once."""
    if not kubectl_json("kafka", "get", "pods", "-l", "strimzi.io/cluster=events")["items"]:
        pytest.skip("Kafka is not deployed; run make up PROFILE=data")
    with ThreadPoolExecutor(len(COUNTS)) as pool:
        return dict(zip(COUNTS, pool.map(arriving, COUNTS, COUNTS.values()), strict=True))


@pytest.mark.parametrize("topic", COUNTS)
def test_real_messages_fit_their_contract(messages: dict[str, list[Message]], topic: str) -> None:
    """With their keys: for spans that is the one trace id in the message."""
    assert len(messages[topic]) >= 20
    broken = [found for key, m in messages[topic] if (found := problems(topic, key, m))]
    assert broken == []


def container_values(found: list[Message]) -> dict[str, dict[str, float]]:
    """Last value of each metric by container of the shop."""
    values: dict[str, dict[str, float]] = defaultdict(dict)
    for _, message in found:
        for resource in message["resourceMetrics"]:
            labels = attributes(resource["resource"]["attributes"])
            for scope in resource["scopeMetrics"]:
                for metric in scope["metrics"]:
                    if "k8s.container.name" not in labels:
                        continue
                    assert labels["k8s.namespace.name"] == "shop"
                    kind = "gauge" if "gauge" in metric else "sum"
                    point = metric[kind]["dataPoints"][-1]
                    value = float(point.get("asDouble", point.get("asInt", 0)))
                    values[metric["name"]][labels["k8s.pod.name"]] = value
    return values


@pytest.fixture(scope="module")
def prometheus() -> Iterator[dict[str, str]]:
    """Port-forward Prometheus."""
    with port_forward("observability", {"kps-prometheus": 9090}) as urls:
        yield urls


def test_cpu_memory_and_restarts_match_prometheus(
    messages: dict[str, list[Message]], prometheus: dict[str, str]
) -> None:
    """The same containers through two ways; in total, since single values move by the second."""
    mine = container_values(messages["otel.metrics"])
    theirs = {
        "container.memory.working_set": "container_memory_working_set_bytes",
        "container.cpu.time": "container_cpu_usage_seconds_total",
        "k8s.container.restarts": "kube_pod_container_status_restarts_total",
    }
    for name, other_name in theirs.items():
        query = f'sum by (pod) ({other_name}{{namespace="shop",container!=""}})'
        other = {r["metric"]["pod"]: float(r["value"][1]) for r in prom(prometheus, query)}
        pods = set(mine[name]) & set(other)
        assert len(pods) >= 15, name
        total = sum(other[pod] for pod in pods)
        assert sum(mine[name][pod] for pod in pods) == pytest.approx(total, rel=0.05), name


def create_event(namespace: str, message: str) -> None:
    """A Kubernetes event as a controller would write it."""
    name = f"opspilot-smoke-{uuid.uuid4().hex[:8]}"
    event = {
        "apiVersion": "v1",
        "kind": "Event",
        "metadata": {"name": name, "namespace": namespace},
        "involvedObject": {"kind": "Pod", "name": "opspilot-smoke", "namespace": namespace},
        "type": "Normal",
        "reason": "Smoke",
        "message": message,
        "source": {"component": "opspilot-smoke"},
    }
    command = [*KUBECTL, "create", "-f", "-"]
    subprocess.run(command, input=json.dumps(event), text=True, check=True, capture_output=True)


def test_only_events_of_the_shop_arrive(messages: dict[str, list[Message]]) -> None:
    """Events of other namespaces would show what the injector does."""
    mark = uuid.uuid4().hex
    with ThreadPoolExecutor(1) as pool:
        found = pool.submit(arriving, "k8s.events", 50, 25000)
        time.sleep(12)  # the consumer has to be there first
        create_event("default", f"foreign {mark}")
        create_event("shop", f"own {mark}")
        events = found.result()
    assert [problems("k8s.events", key, event) for key, event in events] == [[]] * len(events)
    text = json.dumps(events)
    assert f"own {mark}" in text
    assert f"foreign {mark}" not in text
