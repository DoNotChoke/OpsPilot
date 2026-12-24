"""Alerts and incidents in Postgres, by the clock of the database."""

import uuid
from collections.abc import Collection, Set
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Protocol

import psycopg

from services.alert_bridge.grouping import Alert, Call, Incident, file_alerts
from services.common.postgres import Postgres, Row

WINDOW = timedelta(minutes=2)  # alerts further apart are different incidents
QUIET = timedelta(seconds=45)  # longer than the 30 s between two evaluations of the rules
OPEN_FOR = timedelta(minutes=30)  # an alert that never ends must not hide later incidents
LOCK = "SELECT pg_advisory_xact_lock(2)"
SCHEMA = """
CREATE TABLE IF NOT EXISTS incidents (
    id text PRIMARY KEY,
    state text NOT NULL DEFAULT 'waiting',
    opened_at timestamptz NOT NULL DEFAULT now(),
    context_id text NOT NULL,
    task_id text,
    sent_at timestamptz
);
CREATE TABLE IF NOT EXISTS alerts (
    fingerprint text NOT NULL,
    starts_at timestamptz NOT NULL,
    ends_at timestamptz,
    name text NOT NULL,
    service text NOT NULL,
    severity text NOT NULL,
    summary text NOT NULL,
    incident_id text NOT NULL REFERENCES incidents,
    received_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (fingerprint, starts_at)
);
CREATE INDEX IF NOT EXISTS alerts_of_incident ON alerts (incident_id)"""


@dataclass
class Record:
    """An incident as it is stored.

    waiting -> sending -> investigating -> paused, completed, failed or lost
    """

    id: str
    state: str
    opened_at: datetime
    context_id: str  # chosen before the first call, to find the task again
    task_id: str | None
    sent_at: datetime | None
    alerts: list[Alert] = field(default_factory=list)


class Store(Protocol):
    """Where alerts and incidents are kept."""

    async def receive(self, alerts: Collection[Alert], calls: Set[Call]) -> list[str]:
        """Keep alerts and file the new ones; returns the incidents that this opened."""

    async def active(self) -> Record | None:
        """The incident that the commander works on, or should already."""

    async def claim(self) -> Record | None:
        """Take the next incident that is ready to be sent."""

    async def update(self, incident: str, state: str, task_id: str | None = None) -> None:
        """Change the state of an incident."""

    async def recent(self) -> list[Record]:
        """The newest incidents, newest first."""


class PostgresStore:
    """Store in two tables."""

    def __init__(self, url: str, quiet: timedelta = QUIET, window: timedelta = WINDOW) -> None:
        """An incident is ready when `quiet` passed without a new alert, at most after `window`."""
        self._db, self._quiet, self._window = Postgres(url, SCHEMA), quiet, window

    async def receive(self, alerts: Collection[Alert], calls: Set[Call]) -> list[str]:
        """One transaction, and one at a time: all of a message is filed, or nothing."""
        opened = []
        async with self._db.connect() as db:
            await db.execute(LOCK)
            unknown = [a for a in {a.key: a for a in alerts}.values() if not await _refresh(db, a)]
            new = [a for a in unknown if not await _long_over(db, a)]
            if not new:
                return []
            sent, known = await self._open(db)
            for found in file_alerts([*known, *new], sent, calls, WINDOW):
                incident = found.id or await _create(db)
                if found.id is None:
                    opened.append(incident)
                await _file(db, incident, found)
        return opened

    async def _open(self, db: psycopg.AsyncConnection[Row]) -> tuple[set[str], list[Alert]]:
        """Incidents that already belong to the commander, and the alerts of all open ones."""
        records = await _records(db, "opened_at > now() - %s", OPEN_FOR)
        sent = {record.id for record in records if record.state != "waiting"}
        return sent, [alert for record in records for alert in record.alerts]

    async def active(self) -> Record | None:
        """At most one, because `claim` is only asked when there is none."""
        async with self._db.connect() as db:
            records = await _records(db, "state IN ('sending', 'investigating')")
        return records[-1] if records else None

    async def claim(self) -> Record | None:
        """Oldest first. From here on it is not merged into another incident."""
        async with self._db.connect() as db:
            await db.execute(LOCK)
            cursor = await db.execute(
                "UPDATE incidents SET state = 'sending' WHERE id = ("
                " SELECT i.id FROM incidents i JOIN alerts a ON a.incident_id = i.id"
                " WHERE i.state = 'waiting' GROUP BY i.id"
                " HAVING max(a.received_at) <= now() - %s OR i.opened_at <= now() - %s"
                " ORDER BY i.opened_at, i.id LIMIT 1) RETURNING id",
                (self._quiet, self._window),
            )
            row = await cursor.fetchone()
            records = await _records(db, "id = %s", row[0]) if row else []
        return records[0] if records else None

    async def update(self, incident: str, state: str, task_id: str | None = None) -> None:
        """`sent_at` is when the task became known."""
        await self._db.rows(
            "UPDATE incidents SET state = %s, task_id = COALESCE(%s, task_id),"
            " sent_at = COALESCE(sent_at, now()) WHERE id = %s RETURNING id",
            state,
            task_id,
            incident,
        )

    async def recent(self) -> list[Record]:
        """The last 50."""
        async with self._db.connect() as db:
            return (await _records(db, "true"))[:50]


async def _refresh(db: psycopg.AsyncConnection[Row], alert: Alert) -> bool:
    """Update an alert that is known; an old message cannot open it again."""
    cursor = await db.execute(
        "UPDATE alerts SET ends_at = COALESCE(%s, ends_at), summary = %s, severity = %s"
        " WHERE fingerprint = %s AND starts_at = %s",
        (alert.ends_at, alert.summary, alert.severity, *alert.key),
    )
    return cursor.rowcount > 0


async def _long_over(db: psycopg.AsyncConnection[Row], alert: Alert) -> bool:
    """Prometheus repeats ended alerts for a while. One that is news now is no incident any more."""
    cursor = await db.execute("SELECT now() - %s::timestamptz > %s", (alert.ends_at, WINDOW))
    row = await cursor.fetchone()
    return bool(row and row[0])


async def _create(db: psycopg.AsyncConnection[Row]) -> str:
    """A new incident with the next number of the day."""
    cursor = await db.execute(
        "WITH day AS (SELECT to_char(now() AT TIME ZONE 'UTC', '\"inc-\"YYYYMMDD\"-\"') AS prefix)"
        " INSERT INTO incidents (id, context_id) SELECT prefix || lpad((1 + COALESCE(("
        "  SELECT max(right(id, 4)::int) FROM incidents WHERE starts_with(id, prefix)), 0)"
        " )::text, 4, '0'), %s FROM day RETURNING id",
        (str(uuid.uuid4()),),
    )
    row = await cursor.fetchone()
    assert row
    return str(row[0])


async def _file(db: psycopg.AsyncConnection[Row], incident: str, found: Incident) -> None:
    """Put alerts under an incident and remove the ones that are now empty."""
    for alert in found.alerts:
        await db.execute(
            "INSERT INTO alerts"
            " (fingerprint, starts_at, ends_at, name, service, severity, summary, incident_id)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)"
            " ON CONFLICT (fingerprint, starts_at)"
            " DO UPDATE SET incident_id = excluded.incident_id",
            (
                *alert.key,
                alert.ends_at,
                alert.name,
                alert.service,
                alert.severity,
                alert.summary,
                incident,
            ),
        )
    await db.execute("DELETE FROM incidents WHERE id = ANY(%s)", (sorted(found.merged),))


async def _records(
    db: psycopg.AsyncConnection[Row], condition: str, *values: object
) -> list[Record]:
    """Incidents that meet a condition with their alerts, newest first."""
    cursor = await db.execute(
        "SELECT id, state, opened_at, context_id, task_id, sent_at FROM incidents"
        f" WHERE {condition} ORDER BY opened_at DESC, id DESC".encode(),
        values,
    )
    records = {row[0]: Record(*row) for row in await cursor.fetchall()}
    cursor = await db.execute(
        "SELECT name, service, severity, summary, starts_at, ends_at, incident_id FROM alerts"
        " WHERE incident_id = ANY(%s) ORDER BY starts_at, service",
        (list(records),),
    )
    alerts: list[tuple[Any, ...]] = await cursor.fetchall()
    for row in alerts:
        records[row[-1]].alerts.append(Alert(*row))
    return list(records.values())
