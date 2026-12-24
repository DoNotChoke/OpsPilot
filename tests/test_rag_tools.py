"""The two tools through a real MCP client, and the ingestion, with a fake index."""

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator
from mcp import Client

from services.common.http import BackendError
from services.rag_mcp.documents import Document, Kind, incident
from services.rag_mcp.index import Found
from services.rag_mcp.ingest import ingest
from services.rag_mcp.tools import build_server

CONTRACTS = Path(__file__).resolve().parents[1] / "contracts"
INCIDENT = {"summary": "slow", "root_cause": "network", "action": "none"}
RUNBOOK = Document("runbook", "a", "A", "text", ("text",))


class Fake:
    """An index with one document of each kind, unless it is empty or down."""

    def __init__(self, empty: bool = False, failures: int = 0) -> None:
        """Fails for the first calls."""
        self.empty, self.failures = empty, failures
        self.asked: list[tuple[Kind, str, int]] = []
        self.kept: list[str] = []

    def _fail(self) -> None:
        """Count down the failures."""
        if self.failures:
            self.failures -= 1
            raise BackendError("Postgres failed: OperationalError")

    async def search(self, kind: Kind, question: str, k: int) -> list[Found]:
        """Always the same document."""
        self.asked.append((kind, question, k))
        self._fail()
        fields = INCIDENT if kind == "incident" else {}
        return [] if self.empty else [Found("x-1", "Title", "# Title", fields, 0.7)]

    async def put(self, documents: Sequence[Document]) -> int:
        """Everything is new."""
        self._fail()
        return len(documents)

    async def keep_only(self, kind: Kind, ids: Sequence[str]) -> None:
        """Remember what stays."""
        assert kind == "runbook"  # incidents come from elsewhere
        self.kept = list(ids)


async def call(fake: Fake, tool: str, **arguments: Any) -> Any:
    """Call a tool once."""
    async with Client(build_server(fake)) as client:
        return await client.call_tool(tool, arguments)


@pytest.mark.parametrize(
    ("tool", "argument", "contract"),
    [
        ("search_runbook", "query", "runbook_search"),
        ("similar_incidents", "description", "similar_incidents"),
    ],
)
async def test_answers_match_their_contract(tool: str, argument: str, contract: str) -> None:
    """With the one argument a model must give."""
    fake = Fake()
    result = await call(fake, tool, **{argument: "it is slow"})
    assert not result.is_error, result.content
    schema = json.loads((CONTRACTS / f"{contract}.schema.json").read_text())
    Draft202012Validator(schema).validate(result.structured_content)
    [found] = next(iter(result.structured_content.values()))
    assert found["score"] == 0.7
    assert [(question, k) for _, question, k in fake.asked] == [("it is slow", 3)]


async def test_no_incidents_is_an_answer_but_no_runbooks_is_an_error() -> None:
    """There are always runbooks, so their absence means that the server has just started."""
    result = await call(Fake(empty=True), "similar_incidents", description="slow")
    assert (result.is_error, result.structured_content) == (False, {"incidents": []})
    result = await call(Fake(empty=True), "search_runbook", query="slow")
    assert result.is_error and "not indexed yet" in result.content[0].text


async def test_a_dead_database_is_an_error_that_can_be_read() -> None:
    """Not an empty answer, which would mean that nothing is known."""
    result = await call(Fake(failures=1), "similar_incidents", description="slow")
    assert result.is_error and "Postgres failed" in result.content[0].text


@pytest.mark.parametrize("arguments", [{"query": ""}, {"query": "x", "k": 0}, {"k": 3}])
async def test_bad_arguments_do_not_reach_the_index(arguments: dict[str, Any]) -> None:
    """The model gets the reason."""
    fake = Fake()
    assert (await call(fake, "search_runbook", **arguments)).is_error
    assert not fake.asked


async def test_the_tools_are_read_only_and_described() -> None:
    """The description is all a model knows."""
    async with Client(build_server(Fake())) as client:
        tools = {tool.name: tool for tool in (await client.list_tools()).tools}
    assert set(tools) == {"search_runbook", "similar_incidents"}
    for tool in tools.values():
        assert tool.annotations and tool.annotations.read_only_hint
        assert "score" in (tool.description or "")


async def test_ingestion_waits_for_the_database() -> None:
    """Postgres may start later than the server."""
    fake = Fake(failures=2)
    await ingest(fake, [RUNBOOK], retry=0)
    assert fake.kept == ["a"]


async def test_ingestion_never_empties_the_index() -> None:
    """No runbooks means a broken image."""
    with pytest.raises(ValueError, match="no runbooks"):
        await ingest(Fake(), [], retry=0)


def test_an_incident_is_found_by_symptom_and_cause() -> None:
    """What was done about it does not make it similar."""
    [piece] = incident("i-1", "payment is slow", "network", "restarted it").pieces
    assert "payment is slow" in piece and "network" in piece and "restarted" not in piece
