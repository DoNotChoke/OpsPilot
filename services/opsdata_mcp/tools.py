"""The MCP tools. Descriptions are written for the model: they are all it knows."""

import inspect
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Annotated

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from services.common.cache import TtlCache
from services.common.http import BackendError
from services.opsdata_mcp.backends.base import (
    CatalogBackend,
    ChangeBackend,
    HealthBackend,
    LogBackend,
    LogSearch,
    RecentChanges,
    ServiceHealth,
    Topology,
    TopologyBackend,
    TraceBackend,
    TraceExemplars,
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
Query = Annotated[
    str, Field(max_length=200, description="Plain text to find in the message, in any case")
]


@dataclass(frozen=True)
class Backends:
    """Where each tool gets its data."""

    catalog: CatalogBackend
    health: HealthBackend
    topology: TopologyBackend
    changes: ChangeBackend
    logs: LogBackend
    traces: TraceBackend


def build_server(backends: Backends, cache_seconds: float = 15) -> MCPServer:
    """The opsdata server on the given backends."""
    mcp = MCPServer("opsdata", instructions="Read-only operational data of the shop.")
    cache = TtlCache(cache_seconds)

    async def answer[T](
        service: str | None, key: tuple[object, ...], load: Callable[[], Awaitable[T]]
    ) -> T:
        """Check the service, then load or reuse a result. Problems are told to the model."""
        try:
            if service is not None:
                known = await cache.get("services", backends.catalog.services)
                if service not in known:
                    raise UnknownServiceError(service, known)
            return await cache.get((*key, service), load)
        except (UnknownServiceError, BackendError) as err:
            raise ToolError(str(err)) from err

    async def get_service_health(service: Service, window: Window = "15m") -> ServiceHealth:
        """How a service is doing: traffic, errors, latency, restarts and resource use.

        p50_ms and p99_ms are what the callers waited, network included; server_p99_ms is the
        service's own work. If only the first is high, the problem is between caller and service.
        anomaly_score (0 to 1) compares with the hour before; anomaly_signal names the reason.
        null means there is no data. rate 0 can mean that callers no longer reach the service.
        """
        return await answer(
            service, ("health", window), lambda: backends.health.get_service_health(service, window)
        )

    async def get_topology(
        service: Service,
        depth: Annotated[int, Field(ge=1, le=3, description="How many calls away")] = 1,
        window: Window = "15m",
    ) -> Topology:
        """Which services call this one (upstream) and which it calls (downstream).

        A failure usually starts downstream and shows upstream. Each edge has its number of calls,
        p99_ms as the caller waited, and error_ratio. calls 0 means that there were calls in the
        last hour, but none now.
        """
        return await answer(
            service,
            ("topology", depth, window),
            lambda: backends.topology.get_topology(service, depth, window),
        )

    async def get_recent_changes(
        service: Service | None = None, since: Window = "1h"
    ) -> RecentChanges:
        """What changed in the shop, newest first: deploy, config, flag or scale.

        Without a service: all changes. Feature flags are always included, because they can change
        any service; their name usually says which. A change shortly before a problem is a
        suspect. An empty list means that nothing changed.
        """
        return await answer(
            service,
            ("changes", since),
            lambda: backends.changes.get_recent_changes(service, since),
        )

    async def search_logs(
        service: Service,
        query: Query | None = None,
        window: Window = "15m",
        limit: Annotated[int, Field(ge=1, le=100, description="Most entries to return")] = 50,
    ) -> LogSearch:
        """Log messages of a service, errors first.

        Similar lines are one entry with their count and the newest message. query is searched in
        the message only, not in the level: leave it out to see all errors and warnings. Databases
        and flagd have no logs here.
        """
        return await answer(
            service,
            ("logs", query, window, limit),
            lambda: backends.logs.search_logs(service, query, window, limit),
        )

    async def get_trace_exemplars(
        service: Service,
        window: Window = "15m",
        only_errors: bool = True,
        limit: Annotated[int, Field(ge=1, le=10, description="Number of requests")] = 5,
    ) -> TraceExemplars:
        """Example requests through a service, with the path to what failed or was slow.

        only_errors true: the newest failed ones; false: those whose callers waited longest. Per
        service on the path, duration_ms is the time inside it, with its own calls, and waited_ms
        what its caller waited: a large gap is the network. An empty list does not rule out that
        calls never arrive: then look at the callers.
        """
        return await answer(
            service,
            ("traces", window, only_errors, limit),
            lambda: backends.traces.get_trace_exemplars(service, window, only_errors, limit),
        )

    read_only = ToolAnnotations(read_only_hint=True, open_world_hint=False)
    for tool in (
        get_service_health,
        get_topology,
        get_recent_changes,
        search_logs,
        get_trace_exemplars,
    ):  # getdoc removes the indentation
        mcp.add_tool(tool, description=inspect.getdoc(tool), annotations=read_only)
    return mcp
