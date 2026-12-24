"""The MCP tools. Descriptions are written for the model: they are all it knows."""

import inspect
import logging
from typing import Annotated, Protocol

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field

from services.common.http import BackendError
from services.rag_mcp.documents import Kind
from services.rag_mcp.index import Found

logger = logging.getLogger(__name__)
Question = Annotated[str, Field(min_length=1, max_length=2000)]
Limit = Annotated[int, Field(ge=1, le=10)]


class Runbook(BaseModel):
    """A runbook that was found."""

    doc_id: str
    title: str
    score: float
    text: str


class RunbookSearch(BaseModel):
    """Answer of search_runbook."""

    runbooks: list[Runbook]


class Incident(BaseModel):
    """A closed incident that was found."""

    incident_id: str
    summary: str
    root_cause: str
    action: str
    score: float


class SimilarIncidents(BaseModel):
    """Answer of similar_incidents."""

    incidents: list[Incident]


class Search(Protocol):
    """Where documents are found."""

    async def search(self, kind: Kind, question: str, k: int) -> list[Found]:
        """The best documents of a kind; empty only if there are none."""


def build_server(index: Search) -> MCPServer:
    """An MCP server with both tools."""
    mcp = MCPServer("rag")

    async def find(kind: Kind, question: str, k: int) -> list[Found]:
        """Search, with an error the model can read."""
        try:
            return await index.search(kind, question, k)
        except BackendError as err:
            logger.warning("search failed", extra={"kind": kind, "error": str(err)})
            raise ToolError(f"The search is not available: {err}. Try again later.") from err

    async def search_runbook(query: Question, k: Limit = 3) -> RunbookSearch:
        """Find runbooks: how to recognise, check, fix and verify a kind of fault.

        Describe the symptom or the cause in plain words, e.g. "pods cannot pull the new image".
        The best match comes first, with its whole text. `score` goes from 0 to 1. There is always
        an answer, so read whether the symptoms fit: below 0.4 they do not.
        """
        found = await find("runbook", query, k)
        if not found:
            raise ToolError("The runbooks are not indexed yet. Try again in a minute.")
        return RunbookSearch(
            runbooks=[
                Runbook(doc_id=doc.id, title=doc.title, score=doc.score, text=doc.text)
                for doc in found
            ]
        )

    async def similar_incidents(description: Question, k: Limit = 3) -> SimilarIncidents:
        """Find closed incidents that looked like this one, with their cause and what was done.

        Describe what you see: the service, the symptom, recent changes. The most similar comes
        first; below a `score` of 0.4 there is hardly a likeness. A past cause is a hint, not
        evidence. The list is empty if no incident has been recorded yet.
        """
        found = await find("incident", description, k)
        return SimilarIncidents(
            incidents=[Incident(incident_id=doc.id, score=doc.score, **doc.fields) for doc in found]
        )

    read_only = ToolAnnotations(read_only_hint=True, open_world_hint=False)
    for tool in (search_runbook, similar_incidents):  # getdoc removes the indentation
        mcp.add_tool(tool, description=inspect.getdoc(tool), annotations=read_only)
    return mcp
