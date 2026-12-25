"""change-publisher without Kafka or a cluster: what is sent, in which order, and what is kept."""

import json
from datetime import UTC, datetime

import pytest

from scripts.topics import problems
from services.change_publisher.publisher import Publisher, record
from services.common.changes import Change
from services.common.http import BackendError


def change(ts: str, target: str = "currency") -> Change:
    """A deploy at some time of 25 December."""
    return Change(ts=f"2026-12-25T{ts}Z", kind="deploy", target=target, detail="image a -> b")


class Shop:
    """Gives one prepared list of changes per look."""

    def __init__(self, *looks: list[Change]) -> None:
        """What each look will find."""
        self.looks = list(looks)

    async def look(self) -> list[Change]:
        """The next list."""
        return self.looks.pop(0)


class Topic:
    """Keeps what was sent; fails while it is `away`."""

    def __init__(self, newest: datetime | None = None) -> None:
        """A topic whose last message has this time."""
        self.last, self.sent, self.away = newest, list[Change](), False

    async def newest(self) -> datetime | None:
        """Time of the last message."""
        if self.away:
            raise BackendError("Kafka is away")
        return self.last

    async def send(self, change: Change) -> None:
        """Keep it."""
        if self.away:
            raise BackendError("Kafka is away")
        self.sent.append(change)


def test_a_record_fits_the_contract() -> None:
    """Key, value and the time of the change, which is not the time of sending."""
    key, value, timestamp = record(change("08:00:00"))
    assert problems("change.events", key.decode(), json.loads(value)) == []
    assert datetime.fromtimestamp(timestamp / 1000, UTC) == datetime(2026, 12, 25, 8, tzinfo=UTC)


async def test_changes_are_sent_once_and_in_order_of_time() -> None:
    """Also those found in the same look."""
    topic = Topic()
    late, early, last = change("08:00:09"), change("08:00:01", "cart"), change("08:01:00")
    publisher = Publisher(Shop([late, early], [last], []), topic)
    for _ in range(3):
        await publisher.look()
        await publisher.deliver()
    assert topic.sent == [early, late, last]


async def test_nothing_is_lost_while_kafka_is_away() -> None:
    """Changes wait and keep their order."""
    topic = Topic()
    changes = [change("08:00:00"), change("08:01:00"), change("08:02:00")]
    publisher = Publisher(Shop(*([c] for c in changes)), topic)
    await publisher.look()
    await publisher.deliver()
    topic.away = True
    for _ in range(2):
        await publisher.look()
        with pytest.raises(BackendError):
            await publisher.deliver()
    topic.away = False
    await publisher.deliver()
    assert topic.sent == changes


async def test_a_restart_repeats_nothing_and_fills_the_gap() -> None:
    """The first look finds old rollouts too; the topic tells which are known.

    A ReplicaSet is a moment younger than the change that made it, so a little later is the same.
    """
    old, same, missed = change("07:00:00"), change("08:00:01"), change("08:10:00")
    topic = Topic(newest=datetime(2026, 12, 25, 8, tzinfo=UTC))
    live = change("08:20:00")
    publisher = Publisher(Shop([old, same, missed], [live]), topic)
    topic.away = True
    await publisher.look()
    with pytest.raises(BackendError):
        await publisher.deliver()
    topic.away = False
    await publisher.look()
    await publisher.deliver()
    assert topic.sent == [missed, live]


async def test_delivering_before_the_first_look_does_not_let_old_changes_through() -> None:
    """The two loops start at the same time."""
    topic = Topic(newest=datetime(2026, 12, 25, 8, tzinfo=UTC))
    publisher = Publisher(Shop([change("07:00:00")]), topic)
    await publisher.deliver()
    await publisher.look()
    await publisher.deliver()
    assert topic.sent == []
