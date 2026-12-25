"""The smoke test of Kafka: what it sends, and what it calls a success."""

import json
import sys
from datetime import UTC, datetime

import pytest

from scripts.kafka_smoke import fresh, main, missing, run
from scripts.topics import problems, registry

NOW = datetime(2026, 12, 25, 8, 0, tzinfo=UTC)
TOPICS = [name for name in registry() if "*" not in name]


@pytest.mark.parametrize("topic", TOPICS)
def test_a_fresh_message_fits_the_contract_and_belongs_to_no_service_of_the_shop(
    topic: str,
) -> None:
    """Consumers must be able to leave test messages out."""
    key, message = fresh(topic, NOW, "ab12")
    assert problems(topic, key, message) == []
    assert "opspilot-smoke" in json.dumps(message)


def test_two_runs_send_different_messages() -> None:
    """An old message must not count as the answer to a new run."""
    later = NOW.replace(minute=1)
    for topic in TOPICS:
        assert fresh(topic, NOW, "ab12") != fresh(topic, later, "cd34")


def test_a_message_counts_only_with_its_own_key() -> None:
    """Lines of other producers are ignored; a changed key or value is a loss."""
    sent = {"a": ("k1", {"x": 1}), "b": ("k2", {"y": 2})}
    lines = ['k1\t{"x": 1}', "null\tgarbage", "no tab", 'k9\t{"y": 2}']
    assert missing(sent, lines) == ["b"]
    assert missing(sent, [*lines, 'k2\t{"y":2}']) == []


def test_output_with_binary_keys_can_be_read() -> None:
    """The collector's keys for logs and metrics are hashes, not text."""
    command = [
        sys.executable,
        "-c",
        r"import os; os.write(1, b'\xe9\xb7\x08\t{}\nk1\t{\"x\": 1}\n')",
    ]
    assert missing({"a": ("k1", {"x": 1})}, run(command).splitlines()) == []


def test_it_refuses_another_cluster(monkeypatch: pytest.MonkeyPatch) -> None:
    """It writes, so it runs only on kind-opspilot."""
    calls: list[list[str]] = []

    def run(command: list[str], stdin: str = "") -> str:
        """Record the command and answer with a foreign context."""
        calls.append(command)
        return "production\n"

    monkeypatch.setattr("scripts.kafka_smoke.run", run)
    assert main() == 2
    assert len(calls) == 1
