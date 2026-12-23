"""Proposals in Postgres, valid for 15 minutes by the clock of the database."""

import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Protocol

import psycopg
from psycopg.types.json import Jsonb

from services.action_mcp.changes import Plan
from services.common.http import BackendError

LIFETIME = timedelta(minutes=15)
TABLE = """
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
)"""


@dataclass(frozen=True)
class Proposal:
    """A tried action that waits for approval. Its id cannot be guessed."""

    incident_id: str
    action: dict[str, Any]
    plan: Plan
    id: str = field(default_factory=lambda: f"prop-{secrets.token_hex(8)}")


class ProposalStore(Protocol):
    """Where proposals wait."""

    async def save(self, proposal: Proposal) -> datetime:
        """Keep a proposal; returns when it expires."""


class PostgresProposals:
    """ProposalStore in a table. One connection per call: there are few, and it heals itself."""

    def __init__(self, url: str, lifetime: timedelta = LIFETIME) -> None:
        """Remember where to connect."""
        self._url, self._lifetime = url, lifetime

    async def save(self, proposal: Proposal) -> datetime:
        """Insert a proposal, creating the table if needed."""
        plan = proposal.plan
        row = await self._one(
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
        assert row is not None
        expires: datetime = row[0]
        return expires

    async def find(self, proposal_id: str) -> Proposal | None:
        """A proposal that has not expired."""
        row = await self._one(
            "SELECT incident_id, action, path, patch, risk, diff FROM proposals"
            " WHERE id = %s AND expires_at > now()",
            proposal_id,
        )
        if row is None:
            return None
        incident_id, action, path, patch, risk, diff = row
        plan = Plan(path=path, patch=patch, risk=risk, diff=diff)
        return Proposal(incident_id=incident_id, action=action, plan=plan, id=proposal_id)

    async def _one(self, query: str, *values: object) -> tuple[Any, ...] | None:
        """Run a statement and return its first row."""
        try:
            async with await psycopg.AsyncConnection.connect(self._url, connect_timeout=5) as db:
                await db.execute(TABLE)
                cursor = await db.execute(query.encode(), values)
                return await cursor.fetchone()
        except psycopg.Error as err:  # its text can contain the connection details
            raise BackendError(f"Postgres failed: {type(err).__name__}") from err
