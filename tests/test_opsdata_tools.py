"""The five tools through a real MCP client, in process, with fake backends."""

import json
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator
from mcp import Client

from services.common.http import BackendError
from services.opsdata_mcp.backends.base import (
    Change,
    Edge,
    Exemplar,
    Hop,
    LogGroup,
    LogSearch,
    RecentChanges,
    ServiceHealth,
    Topology,
    TraceExemplars,
)
from services.opsdata_mcp.tools import Backends, build_server

CONTRACTS = Path(__file__).resolve().parents[1] / "contracts"
TOOLS = {
    "get_service_health": "service_health",
    "get_topology": "topology",
    "get_recent_changes": "recent_changes",
    "search_logs": "log_search",
    "get_trace_exemplars": "trace_exemplars",
}
TS = "2026-12-23T12:00:00Z"


class Fake:
    """All backends in one, for a shop with a single service. Counts its calls."""

    def __init__(self) -> None:
        """No calls yet."""
        self.calls: list[str] = []

    async def services(self) -> list[str]:
        """The only service."""
        return ["payment"]

    async def get_service_health(self, service: str, window: str) -> ServiceHealth:
        """A calm service."""
        self.calls.append("health")
        numbers = dict.fromkeys(
            ("error_ratio", "p50_ms", "p99_ms", "server_p99_ms", "memory_saturation"), 0.5
        )
        return ServiceHealth(
            service=service,
            window=window,
            rate=1,
            restarts=0,
            unready_pods=0,
            cpu_saturation=None,
            anomaly_score=0,
            anomaly_signal=None,
            **numbers,
        )

    async def get_topology(self, service: str, depth: int, window: str) -> Topology:
        """One caller."""
        edge = Edge(caller="checkout", to=service, calls=0, p99_ms=None, error_ratio=None)
        return Topology(
            service=service, window=window, upstream=["checkout"], downstream=[], edges=[edge]
        )

    async def get_recent_changes(self, service: str | None, since: str) -> RecentChanges:
        """One flag."""
        change = Change(ts=TS, kind="flag", target="paymentFailure", detail="off -> on")
        return RecentChanges(since=since, changes=[change])

    async def search_logs(
        self, service: str, query: str | None, window: str, limit: int
    ) -> LogSearch:
        """Loki is down when asked for `down`."""
        self.calls.append("logs")
        if query == "down":
            raise BackendError("Loki did not answer: ConnectError")
        logs = [LogGroup(ts=TS, level="error", template_id="0123abcd", count=2, message="x")]
        return LogSearch(service=service, window=window, scanned=2, logs=logs)

    async def get_trace_exemplars(
        self, service: str, window: str, only_errors: bool, limit: int
    ) -> TraceExemplars:
        """One request."""
        hop = Hop(service=service, operation="Charge", duration_ms=1, waited_ms=None, error=True)
        trace = Exemplar(
            trace_id="a" * 32, ts=TS, root_span="x", duration_ms=1, error="no", path=[hop]
        )
        return TraceExemplars(service=service, window=window, traces=[trace])


async def call(tool: str, arguments: dict[str, Any], fake: Fake | None = None) -> Any:
    """Call a tool once."""
    fake = fake or Fake()
    async with Client(build_server(Backends(*[fake] * 6))) as client:
        return await client.call_tool(tool, arguments)


@pytest.mark.parametrize(("tool", "contract"), TOOLS.items())
async def test_answers_match_their_contract(tool: str, contract: str) -> None:
    """With the arguments a model must give at least."""
    result = await call(tool, {} if tool == "get_recent_changes" else {"service": "payment"})
    assert not result.is_error, result.content
    schema = json.loads((CONTRACTS / f"{contract}.schema.json").read_text())
    for value in (result.structured_content, json.loads(result.content[0].text)):
        Draft202012Validator(schema).validate(value)
    assert result.structured_content.get("window", "15m") == "15m"


@pytest.mark.parametrize("tool", TOOLS)
async def test_a_wrong_name_tells_the_model_what_exists(tool: str) -> None:
    """An empty answer would look like a healthy service."""
    result = await call(tool, {"service": "payments"})
    assert result.is_error
    assert "payments" in result.content[0].text and "known: payment" in result.content[0].text


@pytest.mark.parametrize("tool", TOOLS)
@pytest.mark.parametrize(
    "arguments",
    [
        {"service": 'x"} or vector(1) #'},
        {"service": ""},
        {"window": "15m] offset 1d", "since": "15m] offset 1d"},
        {"window": "7h", "since": "7h"},
        {"window": "0m", "since": "0m"},
        {"window": "400m", "since": "400m"},
    ],
)
async def test_input_cannot_change_the_query(tool: str, arguments: dict[str, str]) -> None:
    """Names and windows end up inside PromQL, LogQL and TraceQL."""
    fake = Fake()
    result = await call(tool, {"service": "payment"} | arguments, fake)
    assert result.is_error
    assert fake.calls == []


async def test_the_tools_describe_themselves() -> None:
    """The model chooses tools by description alone."""
    async with Client(build_server(Backends(*[Fake()] * 6))) as client:
        tools = {tool.name: tool for tool in (await client.list_tools()).tools}
    assert set(tools) == set(TOOLS)
    for tool in tools.values():
        assert tool.annotations and tool.annotations.read_only_hint
        assert tool.description and "  " not in tool.description  # indentation costs tokens
        for name, field in tool.input_schema["properties"].items():
            assert "description" in str(field) or name == "only_errors", (tool.name, name)


async def test_repeated_questions_are_answered_from_memory() -> None:
    """Several agents look at the same incident at the same time."""
    fake = Fake()
    async with Client(build_server(Backends(*[fake] * 6))) as client:
        for window in ("15m", "15m", "5m"):
            await client.call_tool("get_service_health", {"service": "payment", "window": window})
        for _ in range(2):
            failed: Any = await client.call_tool(
                "search_logs", {"service": "payment", "query": "down"}
            )
    assert fake.calls == ["health", "health", "logs", "logs"]
    assert "Loki did not answer" in failed.content[0].text
