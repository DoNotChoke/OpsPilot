"""Kafka on the kind cluster: the topics exist as declared and carry messages."""

import pytest

from scripts.kafka_smoke import kafka, main
from tests.integration.support import kubectl_json
from tests.test_topics import topic_specs

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module", autouse=True)
def broker() -> None:
    """Skip unless a data profile is up."""
    pods = kubectl_json("kafka", "get", "pods", "-l", "strimzi.io/cluster=events")["items"]
    if not pods:
        pytest.skip("Kafka is not deployed; run make up PROFILE=data")


def test_the_broker_has_the_topics_of_the_registry() -> None:
    """Nothing is missing and nothing was created by accident."""
    names = kafka("kafka-topics", "--list", "--exclude-internal").split()
    assert set(names) == set(topic_specs())


def test_every_topic_carries_a_message() -> None:
    """Written and read back with the same key and value."""
    assert main() == 0


def test_a_topic_outside_the_registry_is_refused() -> None:
    """A typo in a producer fails instead of making a new topic."""
    kafka("kafka-console-producer", "--topic", "otel.span", "--max-block-ms", "3000", stdin="x\n")
    assert "otel.span" not in kafka("kafka-topics", "--list").split()
