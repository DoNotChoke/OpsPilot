"""Proposals and the events of each incident in Postgres, by the clock of the database."""

import secrets
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

import psycopg
from psycopg.types.json import Jsonb

from services.action_mcp.allowlist import NotAllowedError
from services.action_mcp.changes import Plan
from services.common.http import BackendError

LIFETIME = timedelta(minutes=15)
MAX_EVENTS = 200
SCHEMA = """
SELECT pg_advisory_xact_lock(1);
CREATE TABLE IF NOT EXISTS proposals (
    id text PRIMARY KEY,
    incident_id text NOT NULL,
    action jsonb NOT NULL,
    path text NOT NULL,
    patch jsonb NOT NULL,
    risk text NOT NULL,
    diff text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL
);
ALTER TABLE proposals ADD COLUMN IF NOT EXISTS used_at timestamptz;
CREATE TABLE IF NOT EXISTS events (
    id text PRIMARY KEY,
    incident_id text NOT NULL,
    ts timestamptz NOT NULL DEFAULT now(),
    tool text NOT NULL,
    outcome text NOT NULL,
    detail text NOT NULL
);
CREATE INDEX IF NOT EXISTS events_of_incident ON events (incident_id, ts)"""


def utc(moment: datetime) -> str:
    """A time as text."""
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True)
class Proposal:
    """A tried action that waits for approval. Its id cannot be guessed."""

    incident_id: str
    action: dict[str, Any]
    plan: Plan
    id: str = field(default_factory=lambda: f"prop-{secrets.token_hex(8)}")


@dataclass(frozen=True)
class Event:
    """One call for an incident; its id is the audit id."""

    id: str
    incident_id: str
    tool: str
    outcome: str
    detail: str
    ts: str = ""  # set by the database


class Store(Protocol):
    """Where proposals wait and events are kept."""

    async def save(self, proposal: Proposal) -> datetime:
        """Keep a proposal; returns when it expires."""

    async def claim(self, proposal_id: str) -> Proposal:
        """Take a proposal for its only use, or NotAllowedError."""

    async def record(self, event: Event) -> None:
        """Keep an event."""

    async def events(self, incident_id: str) -> list[Event]:
        """The newest events of an incident, oldest first."""


class PostgresStore:
    """Store in two tables. One connection per call: there are few, and it heals itself."""

    def __init__(self, url: str, lifetime: timedelta = LIFETIME) -> None:
        """Remember where to connect."""
        self._url, self._lifetime = url, lifetime
        self._ready = False

    async def save(self, proposal: Proposal) -> datetime:
        """Insert a proposal."""
        plan = proposal.plan
        [row] = await self._rows(
            "INSERT INTO proposals (id, incident_id, action, path, patch, risk, diff, expires_at)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, now() + %s) RETURNING expires_at",
            proposal.id,
            proposal.incident_id,
            Jsonb(proposal.action),
            plan.path,
            Jsonb(plan.patch),
            plan.risk,
            plan.diff,
            self._lifetime,
        )
        expires: datetime = row[0]
        return expires

    async def claim(self, proposal_id: str) -> Proposal:
        """Mark a proposal as used in one statement, so that two calls cannot both get it."""
        rows = await self._rows(
            "UPDATE proposals SET used_at = now()"
            " WHERE id = %s AND used_at IS NULL AND expires_at > now()"
            " RETURNING incident_id, action, path, patch, risk, diff",
            proposal_id,
        )
        if not rows:
            raise NotAllowedError(await self._why_not(proposal_id))
        [(incident_id, action, path, patch, risk, diff)] = rows
        plan = Plan(path=path, patch=patch, risk=risk, diff=diff)
        return Proposal(incident_id=incident_id, action=action, plan=plan, id=proposal_id)

    async def _why_not(self, proposal_id: str) -> str:
        """Why a proposal cannot be used."""
        query = "SELECT used_at, expires_at FROM proposals WHERE id = %s"
        rows = await self._rows(query, proposal_id)
        if not rows:
            return "There is no such proposal. Use the proposal_id from propose_remediation."
        [(used, expired)] = rows
        if used:
            return f"This proposal was already used at {utc(used)}. Propose again if needed."
        return f"This proposal expired at {utc(expired)}. Propose again."

    async def record(self, event: Event) -> None:
        """Insert an event."""
        await self._rows(
            "INSERT INTO events (id, incident_id, tool, outcome, detail)"
            " VALUES (%s, %s, %s, %s, %s) RETURNING id",
            event.id,
            event.incident_id,
            event.tool,
            event.outcome,
            event.detail,
        )

    async def events(self, incident_id: str) -> list[Event]:
        """Select the events of an incident."""
        rows = await self._rows(
            "SELECT id, incident_id, tool, outcome, detail, ts FROM events"
            " WHERE incident_id = %s ORDER BY ts DESC LIMIT %s",
            incident_id,
            MAX_EVENTS,
        )
        return [
            Event(
                id=id_, incident_id=incident, tool=tool, outcome=outcome, detail=detail, ts=utc(ts)
            )
            for id_, incident, tool, outcome, detail, ts in reversed(rows)
        ]

    async def _rows(self, query: str, *values: object) -> list[tuple[Any, ...]]:
        """Run a statement and return its rows, creating the tables first if needed."""
        try:
            async with await psycopg.AsyncConnection.connect(self._url, connect_timeout=5) as db:
                if not self._ready:
                    await db.execute(SCHEMA.encode())
                    await db.commit()
                    self._ready = True
                cursor = await db.execute(query.encode(), values)
                return await cursor.fetchall()
        except psycopg.Error as err:  # its text can contain the connection details
            self._ready = False
            raise BackendError(f"Postgres failed: {type(err).__name__}") from err
