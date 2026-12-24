"""Bring the runbooks into the index when the server starts."""

import asyncio
import logging
from collections.abc import Sequence
from typing import Protocol

from services.common.http import BackendError
from services.rag_mcp.documents import Document, Kind

logger = logging.getLogger(__name__)
RETRY_SECONDS = 10.0


class Target(Protocol):
    """Where documents are kept."""

    async def put(self, documents: Sequence[Document]) -> int:
        """Add or replace documents; returns how many changed."""

    async def keep_only(self, kind: Kind, ids: Sequence[str]) -> None:
        """Remove the other documents of a kind."""


async def ingest(
    index: Target, documents: Sequence[Document], retry: float = RETRY_SECONDS
) -> None:
    """Make the index hold exactly these runbooks. Tries until the database answers."""
    if not documents:
        raise ValueError("no runbooks; the index would be emptied")
    while True:
        try:
            changed = await index.put(documents)
            await index.keep_only("runbook", [document.id for document in documents])
        except BackendError as err:
            logger.warning("runbooks not indexed", extra={"error": str(err)})
            await asyncio.sleep(retry)
        else:
            logger.info("runbooks indexed", extra={"total": len(documents), "changed": changed})
            return
