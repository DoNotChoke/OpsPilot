"""get_recent_changes: the changes that comparing snapshots of the shop has shown."""

import asyncio
import logging
from collections import deque
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta

from services.common.changes import Change, Comparison, Json, ShopWatcher, text
from services.common.http import BackendError
from services.opsdata_mcp.backends.base import RecentChanges, span_of

logger = logging.getLogger(__name__)

STALE = timedelta(minutes=1)


class ChangeLog(Comparison):
    """Remembers the last changes in memory."""

    def __init__(self) -> None:
        """Start without knowledge."""
        super().__init__()
        self._changes: deque[Change] = deque(maxlen=1000)

    def observe(
        self, deployments: Iterable[Json], history: Iterable[Json], flag_map: Json, now: datetime
    ) -> list[Change]:
        """Compare with the last snapshot and keep what is new."""
        changes = super().observe(deployments, history, flag_map, now)
        self._changes.extend(changes)
        return changes

    def since(self, service: str | None, since: str, now: datetime) -> RecentChanges:
        """Changes of a service, newest first. Flags are always included."""
        if self.seen is None or now - self.seen > STALE:
            raise BackendError("the state of the shop is not known at the moment")
        start = text(now - span_of(since))
        found = [
            change
            for change in self._changes
            if change.ts >= start and (service in (None, change.target) or change.kind == "flag")
        ]
        found.sort(key=lambda change: change.ts, reverse=True)
        return RecentChanges(since=since, changes=found)


class KubernetesChanges:
    """ChangeBackend on the Kubernetes API."""

    def __init__(self, url: str, namespace: str, interval: float = 5) -> None:
        """Watch one namespace."""
        self._log, self._interval = ChangeLog(), interval
        self._shop = ShopWatcher(url, namespace, self._log)

    async def watch(self) -> None:
        """Look again every few seconds, for as long as the server runs."""
        while True:
            try:
                await self._shop.look()
            except BackendError as err:
                logger.warning("no snapshot of the shop: %s", err)
            except Exception:  # keep looking; meanwhile the tool reports that it is blind
                logger.exception("cannot compare snapshots of the shop")
            await asyncio.sleep(self._interval)

    async def get_recent_changes(self, service: str | None, since: str) -> RecentChanges:
        """What the snapshots showed."""
        return self._log.since(service, since, datetime.now(UTC))
