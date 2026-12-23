"""services/common: what every MCP server gets for free."""

import asyncio
import json
import logging
import sys

import httpx2
import pytest
from mcp import Client
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from opentelemetry.sdk.trace import TracerProvider

from services.common.app import create_app
from services.common.cache import TtlCache
from services.common.logs import JsonFormatter, configure_logs


def server() -> MCPServer:
    """A server with one tool that works and one that fails."""
    mcp = MCPServer("demo")

    @mcp.tool()
    def add(a: int, b: int) -> int:
        """Add two numbers."""
        return a + b

    @mcp.tool()
    def fail() -> str:
        """Always fails."""
        raise ToolError("no")

    return mcp


async def get(path: str, mcp: MCPServer) -> httpx2.Response:
    """GET from the HTTP app, without a network."""
    transport = httpx2.ASGITransport(app=create_app(mcp))
    async with httpx2.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.get(path)


async def test_health_check() -> None:
    """The probe of every pod."""
    response = await get("/healthz", server())
    assert (response.status_code, response.json()) == (200, {"status": "ok"})


async def test_tool_calls_are_counted_by_outcome() -> None:
    """Duration per tool, for p95 and error rates."""
    mcp = server()
    create_app(mcp)
    async with Client(mcp) as client:
        await client.call_tool("add", {"a": 1, "b": 2})
        await client.call_tool("fail", {})
    text = (await get("/metrics", mcp)).text
    lines = [line for line in text.splitlines() if line.startswith("mcp_tool_duration_seconds_co")]
    assert any('tool="add"' in line and 'outcome="ok"' in line for line in lines), text
    assert any('tool="fail"' in line and 'outcome="error"' in line for line in lines), text


def record(message: str) -> logging.LogRecord:
    """A log record with an extra field."""
    result = logging.LogRecord("demo", logging.INFO, "f.py", 1, message, (), None)
    result.tool = "add"
    return result


def test_logs_are_json_with_the_trace_id() -> None:
    """Loki to Tempo links need the id."""
    tracer = TracerProvider().get_tracer("test")
    with tracer.start_as_current_span("work") as span:
        line = json.loads(JsonFormatter().format(record("hi\nthere")))
    assert line["trace_id"] == format(span.get_span_context().trace_id, "032x")
    assert (line["level"], line["message"], line["tool"]) == ("INFO", "hi\nthere", "add")


def test_logs_outside_a_trace_and_with_an_exception() -> None:
    """No trace id is better than a zero one."""
    entry = record("broken")
    with pytest.raises(ValueError, match="boom"):
        raise ValueError("boom")
    try:
        raise ValueError("boom")
    except ValueError:
        entry.exc_info = sys.exc_info()
    line = json.loads(JsonFormatter().format(entry))
    assert "trace_id" not in line
    assert "ValueError: boom" in line["exception"]


def test_backend_requests_are_not_logged(capsys: pytest.CaptureFixture[str]) -> None:
    """One tool call makes about twenty queries."""
    root = logging.getLogger()
    level, handlers = root.level, root.handlers[:]
    try:
        configure_logs("INFO")
        logging.getLogger("httpx2").info("GET /query")
        logging.getLogger("services").info("tool call")
    finally:
        root.setLevel(level)
        root.handlers[:] = handlers
    assert [json.loads(line)["message"] for line in capsys.readouterr().out.splitlines()] == [
        "tool call"
    ]


async def test_background_loops_live_as_long_as_the_app() -> None:
    """Started once, stopped at the end."""
    events = []

    async def loop() -> None:
        """Runs until it is cancelled."""
        events.append("start")
        try:
            await asyncio.sleep(60)
        finally:
            events.append("stop")

    app = create_app(server(), [loop])
    async with app.router.lifespan_context(app):
        await asyncio.sleep(0)
        assert events == ["start"]
    assert events == ["start", "stop"]


async def test_the_cache_forgets() -> None:
    """After its time, and the oldest entry when it is full."""
    loads = []

    async def ask(cache: TtlCache, key: str) -> str:
        """Load a key through the cache."""

        async def load() -> str:
            """Note the load."""
            loads.append(key)
            return key

        return await cache.get(key, load)

    kept = TtlCache(60, size=2)
    for key in ("a", "a", "b", "c", "b", "a"):
        assert await ask(kept, key) == key
    assert loads == ["a", "b", "c", "a"]
    expired = TtlCache(0)
    await ask(expired, "z")
    await ask(expired, "z")
    assert loads[-2:] == ["z", "z"]
