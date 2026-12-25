"""The Kafka topic change.events."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime

from aiokafka import AIOKafkaConsumer, AIOKafkaProducer
from aiokafka.errors import KafkaError

from services.change_publisher.publisher import record
from services.common.changes import Change
from services.common.http import BackendError


@asynccontextmanager
async def readable_errors() -> AsyncIterator[None]:
    """Turn errors of the client into BackendError."""
    try:
        yield
    except (KafkaError, TimeoutError, OSError) as err:
        raise BackendError(f"Kafka: {type(err).__name__} {err}".strip()) from err


class KafkaTopic:
    """One topic on one cluster."""

    def __init__(self, bootstrap: str, name: str, timeout: float = 10) -> None:
        """Connect only when it is needed."""
        self._bootstrap, self._name, self._timeout = bootstrap, name, timeout
        self._producer: AIOKafkaProducer | None = None

    async def newest(self) -> datetime | None:
        """Timestamp of the last message of all partitions."""
        consumer = AIOKafkaConsumer(self._name, bootstrap_servers=self._bootstrap)
        async with readable_errors():
            try:
                async with asyncio.timeout(self._timeout):
                    await consumer.start()
                    partitions = consumer.assignment()
                    start = await consumer.beginning_offsets(partitions)
                    end = await consumer.end_offsets(partitions)
                    times = []
                    for partition in partitions:
                        if end[partition] > start[partition]:
                            consumer.seek(partition, end[partition] - 1)
                            times.append((await consumer.getone(partition)).timestamp)
            finally:
                await consumer.stop()
        return datetime.fromtimestamp(max(times) / 1000, UTC) if times else None

    async def send(self, change: Change) -> None:
        """Write one change. After an error the next one starts with a new connection."""
        key, value, timestamp = record(change)
        async with readable_errors():
            try:
                if self._producer is None:
                    self._producer = AIOKafkaProducer(
                        bootstrap_servers=self._bootstrap,
                        enable_idempotence=True,
                        request_timeout_ms=int(self._timeout * 1000),
                    )
                    await self._producer.start()
                await self._producer.send_and_wait(
                    self._name, value, key=key, timestamp_ms=timestamp
                )
            except BaseException:
                broken, self._producer = self._producer, None
                if broken:
                    await broken.stop()
                raise
