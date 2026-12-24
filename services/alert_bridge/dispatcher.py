"""Give incidents to the commander, one at a time, each exactly once."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Protocol

from opentelemetry import metrics, trace

from services.alert_bridge.commander import Task
from services.alert_bridge.grouping import incident_text
from services.alert_bridge.store import Record, Store
from services.common.http import BackendError

logger = logging.getLogger(__name__)
tracer = trace.get_tracer(__name__)
EVERY = 5.0  # seconds
GIVE_UP = timedelta(minutes=10)  # a task stays `working` forever when its agent's pod dies
STATES = {  # of A2A; all others are failures
    "submitted": "investigating",
    "working": "investigating",
    "input-required": "paused",
    "completed": "completed",
}
INCIDENTS = metrics.get_meter(__name__).create_counter(
    "alert_bridge_incidents", description="Incidents that reached a state"
)


class Tasks(Protocol):
    """The commander's tasks."""

    async def find(self, context: str) -> Task | None:
        """The task of a context, if there is one."""

    async def start(self, context: str, text: str) -> Task:
        """Start a task."""

    async def get(self, task: str) -> Task:
        """The task now."""


class Dispatcher:
    """Moves incidents from one state to the next. All it knows is in the store."""

    def __init__(
        self,
        store: Store,
        commander: Tasks,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        """Clock and sleep can be replaced in tests."""
        self._store, self._commander = store, commander
        self._now, self._sleep = now, sleep

    async def run(self) -> None:
        """Forever. After an error the same step is tried again."""
        while True:
            try:
                await self.step()
            except BackendError as err:
                logger.warning("will try again", extra={"error": str(err)})
            except Exception:  # without this loop no incident is ever sent
                logger.exception("step failed")
            await self._sleep(EVERY)

    async def step(self) -> None:
        """Send the next incident, or see how far the commander is with the current one."""
        incident = await self._store.active() or await self._store.claim()
        if incident is None:
            return
        with tracer.start_as_current_span("incident", attributes={"incident_id": incident.id}):
            if incident.state == "sending":
                task = await self._send(incident)
            elif incident.sent_at and self._now() - incident.sent_at > GIVE_UP:
                return await self._move(incident, "lost")
            else:
                task = await self._commander.get(str(incident.task_id))
            await self._move(incident, STATES.get(task.state, "failed"), task)

    async def _send(self, incident: Record) -> Task:
        """Start the task, unless an earlier try did and did not live to write it down."""
        if task := await self._commander.find(incident.context_id):
            return task
        text = incident_text(incident.id, incident.alerts)
        return await self._commander.start(incident.context_id, text)

    async def _move(self, incident: Record, state: str, task: Task | None = None) -> None:
        """Write down a new state."""
        if state == incident.state:
            return
        await self._store.update(incident.id, state, task.id if task else None)
        INCIDENTS.add(1, {"state": state})
        facts = {"incident_id": incident.id, "state": state, "alerts": len(incident.alerts)}
        logger.info("incident", extra=facts)
