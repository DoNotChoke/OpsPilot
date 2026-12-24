"""What every service has: /healthz, /metrics, traces, loops; and an MCP server at /mcp."""

import asyncio
import logging
import os
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from typing import Any

import prometheus_client
import uvicorn
from mcp.server import MCPServer
from mcp.server.context import CallNext, HandlerResult, ServerRequestContext
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import CallToolResult
from opentelemetry import metrics, trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.exporter.prometheus import PrometheusMetricReader
from opentelemetry.instrumentation.asgi import OpenTelemetryMiddleware
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from services.common.logs import configure_logs

logger = logging.getLogger(__name__)
Background = Sequence[Callable[[], Awaitable[None]]]

metrics.set_meter_provider(MeterProvider(metric_readers=[PrometheusMetricReader()]))
DURATION = metrics.get_meter(__name__).create_histogram(
    "mcp_tool_duration",
    unit="s",
    description="Duration of tool calls",
    explicit_bucket_boundaries_advisory=[0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10],
)


async def observe_calls(ctx: ServerRequestContext[Any, Any], call_next: CallNext) -> HandlerResult:
    """MCP middleware: measure and log each tool call, but never its arguments' content."""
    if ctx.method != "tools/call":
        return await call_next(ctx)
    tool = str((ctx.params or {}).get("name"))
    outcome = "error"
    start = time.perf_counter()
    try:
        result = await call_next(ctx)
        match result:
            case CallToolResult(is_error=True) | {"isError": True}:
                pass
            case _:
                outcome = "ok"
        return result
    finally:
        seconds = time.perf_counter() - start
        DURATION.record(seconds, {"tool": tool, "outcome": outcome})
        extra = {"tool": tool, "outcome": outcome, "duration_ms": round(seconds * 1000, 1)}
        logger.info("tool call", extra=extra)


def add_basics(app: Starlette, background: Background = ()) -> Starlette:
    """Add health check and metrics to an app, and loops that run as long as it does."""

    async def healthz(_: Request) -> Response:
        """Liveness and readiness."""
        return JSONResponse({"status": "ok"})

    async def prometheus(_: Request) -> Response:
        """Metrics for Prometheus."""
        body = prometheus_client.generate_latest()
        return Response(body, media_type=prometheus_client.CONTENT_TYPE_LATEST)

    inner = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(app: Starlette) -> AsyncIterator[Any]:
        """Start the loops with the app and stop them with it."""
        async with inner(app) as state:
            tasks = [asyncio.ensure_future(loop()) for loop in background]
            try:
                yield state
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)

    app.router.lifespan_context = lifespan
    app.add_route("/healthz", healthz)
    app.add_route("/metrics", prometheus)
    return app


def create_app(mcp: MCPServer, background: Background = ()) -> Starlette:
    """The HTTP app of an MCP server; each tool call gives a log line and a metric."""
    mcp.middleware.append(observe_calls)
    app = mcp.streamable_http_app(
        stateless_http=True,
        json_response=True,
        # Browsers are refused by Origin. The gateway is in front, so any Host is fine.
        transport_security=TransportSecuritySettings(validate_host=False),
    )
    return add_basics(app, background)


def serve(
    mcp: MCPServer, port: int = 8000, log_level: str = "INFO", background: Background = ()
) -> None:
    """Run an MCP server."""
    run(create_app(mcp, background), port, log_level)


def run(app: Starlette, port: int, log_level: str) -> None:
    """Run an app. Traces are exported when OTEL_EXPORTER_OTLP_ENDPOINT is set."""
    configure_logs(log_level)
    if os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT"):
        provider = TracerProvider()  # name and attributes come from OTEL_* variables
        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
        trace.set_tracer_provider(provider)
    traced = OpenTelemetryMiddleware(
        app, excluded_urls="healthz,metrics", exclude_spans=["receive", "send"]
    )
    uvicorn.run(traced, host="0.0.0.0", port=port, log_config=None, access_log=False)
