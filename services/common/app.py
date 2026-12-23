"""HTTP app around an MCP server: /mcp, /healthz, /metrics, traces and one log line per call."""

import logging
import os
import time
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


def create_app(mcp: MCPServer) -> Starlette:
    """The HTTP app of a server. Stateless, so any replica can answer any request."""
    mcp.middleware.append(observe_calls)

    async def healthz(_: Request) -> Response:
        """Liveness and readiness."""
        return JSONResponse({"status": "ok"})

    async def prometheus(_: Request) -> Response:
        """Metrics for Prometheus."""
        body = prometheus_client.generate_latest()
        return Response(body, media_type=prometheus_client.CONTENT_TYPE_LATEST)

    app = mcp.streamable_http_app(
        stateless_http=True,
        json_response=True,
        # Browsers are refused by Origin. The gateway is in front, so any Host is fine.
        transport_security=TransportSecuritySettings(validate_host=False),
    )
    app.add_route("/healthz", healthz)
    app.add_route("/metrics", prometheus)
    return app


def serve(mcp: MCPServer, port: int = 8000, log_level: str = "INFO") -> None:
    """Run a server. Traces are exported when OTEL_EXPORTER_OTLP_ENDPOINT is set."""
    configure_logs(log_level)
    if os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT"):
        provider = TracerProvider()  # name and attributes come from OTEL_* variables
        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
        trace.set_tracer_provider(provider)
    app = OpenTelemetryMiddleware(
        create_app(mcp), excluded_urls="healthz,metrics", exclude_spans=["receive", "send"]
    )
    uvicorn.run(app, host="0.0.0.0", port=port, log_config=None, access_log=False)
