"""Statements on a service's own database in the shared Postgres."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import psycopg

from services.common.http import BackendError

Row = tuple[Any, ...]


class Postgres:
    """One connection per use: there are few calls, and it heals itself."""

    def __init__(self, url: str, schema: str) -> None:
        """Remember where to connect, and the statements that create the tables."""
        self._url, self._schema = url, schema
        self._ready = False

    @asynccontextmanager
    async def connect(self) -> AsyncIterator[psycopg.AsyncConnection[Row]]:
        """A transaction, committed at the end. Creates the tables first if needed."""
        try:
            async with await psycopg.AsyncConnection.connect(self._url, connect_timeout=5) as db:
                if not self._ready:  # the lock is for two pods that start together
                    await db.execute(f"SELECT pg_advisory_xact_lock(1); {self._schema}".encode())
                    await db.commit()
                    self._ready = True
                yield db
        except psycopg.Error as err:  # its text can contain the connection details
            self._ready = False
            raise BackendError(f"Postgres failed: {type(err).__name__}") from err

    async def rows(self, query: str, *values: object) -> list[Row]:
        """Run one statement and return its rows."""
        async with self.connect() as db:
            cursor = await db.execute(query.encode(), values)
            return await cursor.fetchall()
