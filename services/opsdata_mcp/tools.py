"""The MCP tools. Descriptions are written for the model: they are all it knows."""

import inspect
from typing import Annotated

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from services.opsdata_mcp.backends.base import (
    BackendError,
    HealthBackend,
    ServiceHealth,
    UnknownServiceError,
)

# Both patterns also keep the values from breaking out of a query.
Service = Annotated[
    str,
    Field(pattern=r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$", description="Service, e.g. payment"),
]
Window = Annotated[
    str,
    Field(
        pattern=r"^([1-9]|[1-9][0-9]|[12][0-9]{2}|3[0-5][0-9]|360)m$|^[1-6]h$",
        description="Time up to now, from 1m to 6h, e.g. 15m",
    ),
]


def build_server(health: HealthBackend) -> MCPServer:
    """The opsdata server on the given backends."""
    mcp = MCPServer("opsdata", instructions="Read-only operational data of the shop.")

    async def get_service_health(service: Service, window: Window = "15m") -> ServiceHealth:
        """How a service is doing: traffic, errors, latency, restarts and resource use.

        p50_ms and p99_ms are what the callers waited, network included; server_p99_ms is the
        service's own work. If only the first is high, the problem is between caller and service.
        anomaly_score (0 to 1) compares with the hour before; anomaly_signal names the reason.
        null means there is no data. rate 0 can mean that callers no longer reach the service.
        """
        try:
            return await health.get_service_health(service, window)
        except (UnknownServiceError, BackendError) as err:
            raise ToolError(str(err)) from err

    read_only = ToolAnnotations(read_only_hint=True, open_world_hint=False)
    for tool in (get_service_health,):  # getdoc removes the indentation
        mcp.add_tool(tool, description=inspect.getdoc(tool), annotations=read_only)
    return mcp
