"""What the tools need from a backend. Phase 2 can swap Prometheus for the lakehouse."""

import asyncio
import re
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, Protocol

import httpx2
from opentelemetry import trace
from pydantic import BaseModel, ConfigDict, Field

Signal = Literal[
    "rate",
    "error_ratio",
    "p99_ms",
    "restarts",
    "unready_pods",
    "cpu_saturation",
    "memory_saturation",
]
ChangeKind = Literal["deploy", "config", "flag", "scale"]
tracer = trace.get_tracer(__name__)


class ServiceHealth(BaseModel):
    """Like every result here: same fields as its schema in contracts/, which explains them."""

    service: str
    window: str
    rate: float
    error_ratio: float | None
    p50_ms: float | None
    p99_ms: float | None
    server_p99_ms: float | None
    restarts: int
    unready_pods: int
    cpu_saturation: float | None
    memory_saturation: float | None
    anomaly_score: float
    anomaly_signal: Signal | None


class Edge(BaseModel):
    """Calls from one service to another."""

    model_config = ConfigDict(populate_by_name=True)

    caller: str = Field(alias="from")
    to: str
    calls: int
    p99_ms: float | None
    error_ratio: float | None


class Topology(BaseModel):
    """Result of get_topology."""

    service: str
    window: str
    upstream: list[str]
    downstream: list[str]
    edges: list[Edge]


class Change(BaseModel):
    """One change in the shop."""

    ts: str
    kind: ChangeKind
    target: str
    detail: str


class RecentChanges(BaseModel):
    """Result of get_recent_changes."""

    since: str
    changes: list[Change]


class LogGroup(BaseModel):
    """Log lines that differ only in ids and numbers."""

    ts: str
    level: str
    template_id: str
    count: int
    message: str


class LogSearch(BaseModel):
    """Result of search_logs."""

    service: str
    window: str
    scanned: int
    logs: list[LogGroup]


class Hop(BaseModel):
    """One service on the path of a request."""

    service: str
    operation: str
    duration_ms: float
    waited_ms: float | None
    error: bool


class Exemplar(BaseModel):
    """One example request."""

    trace_id: str
    ts: str
    root_span: str
    duration_ms: float
    error: str | None
    path: list[Hop]


class TraceExemplars(BaseModel):
    """Result of get_trace_exemplars."""

    service: str
    window: str
    traces: list[Exemplar]


class UnknownServiceError(Exception):
    """The shop has no such service."""

    def __init__(self, service: str, known: Sequence[str]) -> None:
        """Name the services that do exist."""
        super().__init__(f"unknown service {service}; known: {', '.join(known)}")


class BackendError(Exception):
    """The backend did not answer."""


class CatalogBackend(Protocol):
    """Knows which services exist."""

    async def services(self) -> list[str]:
        """Names of all services in the shop."""
        ...


class HealthBackend(Protocol):
    """Source of service health."""

    async def get_service_health(self, service: str, window: str) -> ServiceHealth:
        """Health of a service over the last `window`."""
        ...


class TopologyBackend(Protocol):
    """Source of the call graph."""

    async def get_topology(self, service: str, depth: int, window: str) -> Topology:
        """Services up to `depth` calls away."""
        ...


class ChangeBackend(Protocol):
    """Source of changes."""

    async def get_recent_changes(self, service: str | None, since: str) -> RecentChanges:
        """Changes of one or all services."""
        ...


class LogBackend(Protocol):
    """Source of logs."""

    async def search_logs(
        self, service: str, query: str | None, window: str, limit: int
    ) -> LogSearch:
        """Log lines that contain `query`, grouped."""
        ...


class TraceBackend(Protocol):
    """Source of traces."""

    async def get_trace_exemplars(
        self, service: str, window: str, only_errors: bool, limit: int
    ) -> TraceExemplars:
        """Example requests through a service."""
        ...


class HttpSource:
    """A JSON API, with a span per query and one kind of error."""

    def __init__(
        self,
        name: str,
        url: str,
        verify: Any = True,
        headers: Callable[[], Mapping[str, str]] = dict,
        parallel: int = 100,
    ) -> None:
        """Connect to a backend; `headers` is asked again for every request."""
        self._name, self._headers = name, headers
        self._free = asyncio.Semaphore(parallel)
        self._http = httpx2.AsyncClient(base_url=url, timeout=5, verify=verify)

    async def get(self, path: str, params: Mapping[str, str | int] | None = None) -> Any:
        """Decoded answer of a GET request."""
        text = str((params or {}).get("query") or (params or {}).get("q") or path)
        attributes = {"db.query.text": text}
        async with self._free:
            with tracer.start_as_current_span(f"{self._name} query", attributes=attributes):
                return await self._get(path, params)

    async def _get(self, path: str, params: Mapping[str, str | int] | None) -> Any:
        """Send the request and name what went wrong."""
        try:
            response = await self._http.get(
                path, params=dict(params or {}), headers=dict(self._headers())
            )
            response.raise_for_status()
        except httpx2.HTTPStatusError as err:
            status = err.response.status_code
            raise BackendError(f"{self._name} answered with status {status}") from err
        except httpx2.HTTPError as err:
            raise BackendError(f"{self._name} did not answer: {type(err).__name__}") from err
        return response.json()


def span_of(window: str) -> timedelta:
    """Length of a window such as 15m or 1h."""
    match = re.fullmatch(r"(\d+)([mh])", window)
    if match is None:
        raise ValueError(f"bad window {window!r}")
    return timedelta(minutes=int(match[1]) * (60 if match[2] == "h" else 1))


def iso(nanoseconds: int) -> str:
    """A Unix time as UTC text with milliseconds."""
    moment = datetime.fromtimestamp(nanoseconds // 1_000_000 / 1000, UTC)
    return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")
