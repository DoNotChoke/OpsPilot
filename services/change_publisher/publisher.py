"""Send what changed in the shop, in order of time, and keep it while Kafka is away."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from typing import Protocol

from opentelemetry import metrics, trace

from services.common.changes import Change, text
from services.common.http import BackendError

logger = logging.getLogger(__name__)
tracer = trace.get_tracer(__name__)
meter = metrics.get_meter(__name__)
SENT = meter.create_counter("change_publisher_sent", description="Changes written to Kafka")
FAILED = meter.create_counter("change_publisher_failed", description="Failed looks and deliveries")

# The ReplicaSet that shows an old rollout is a moment younger than the change that made it.
SAME = timedelta(seconds=5)


class Shop(Protocol):
    """Finds changes."""

    async def look(self) -> list[Change]:
        """What is new since the last look; the first one finds old rollouts too."""
        ...


class Topic(Protocol):
    """Where changes go."""

    async def newest(self) -> datetime | None:
        """Time of the newest change in the topic."""
        ...

    async def send(self, change: Change) -> None:
        """Write one change and wait until it is stored."""
        ...


def record(change: Change) -> tuple[bytes, bytes, int]:
    """Key, value and timestamp (ms) of the message for a change."""
    happened = datetime.fromisoformat(change.ts)
    return (
        change.target.encode(),
        change.model_dump_json().encode(),
        int(happened.timestamp() * 1e3),
    )


class Publisher:
    """Looking and delivering are separate, so that a slow Kafka hides no change."""

    def __init__(self, shop: Shop, topic: Topic) -> None:
        """Start with nothing to send."""
        self._shop, self._topic = shop, topic
        self._waiting: list[Change] = []
        self._resumed = False

    async def look(self) -> None:
        """Queue what changed."""
        self._waiting += sorted(await self._shop.look(), key=lambda change: change.ts)

    async def deliver(self) -> None:
        """Send the queue, oldest first. What is not confirmed stays in it."""
        if self._waiting and not self._resumed:
            newest = await self._topic.newest()
            known = text(newest + SAME) if newest else ""
            self._waiting = [change for change in self._waiting if change.ts > known]
            self._resumed = True
        while self._waiting:
            change = self._waiting[0]
            about = {"kind": change.kind, "target": change.target}
            with tracer.start_as_current_span("publish change", attributes=about):
                await self._topic.send(change)
                logger.info("change published", extra={**about, "changed_at": change.ts})
            SENT.add(1, {"kind": change.kind})
            del self._waiting[0]


async def repeat(step: Callable[[], Awaitable[None]], seconds: float) -> None:
    """Run a step again and again, whatever happens to it."""
    name = getattr(step, "__name__", "step")
    while True:
        try:
            await step()
        except BackendError as err:
            FAILED.add(1, {"step": name})
            logger.warning("cannot %s: %s", name, err)
        except Exception:
            FAILED.add(1, {"step": name})
            logger.exception("cannot %s", name)
        await asyncio.sleep(seconds)
