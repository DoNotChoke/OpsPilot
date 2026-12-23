"""What the tools need from a backend. Phase 2 can swap Prometheus for the lakehouse."""

from collections.abc import Sequence
from typing import Literal, Protocol

from pydantic import BaseModel

Signal = Literal[
    "rate",
    "error_ratio",
    "p99_ms",
    "restarts",
    "unready_pods",
    "cpu_saturation",
    "memory_saturation",
]


class ServiceHealth(BaseModel):
    """Same fields as contracts/service_health.schema.json, which explains them."""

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


class UnknownServiceError(Exception):
    """The shop has no such service."""

    def __init__(self, service: str, known: Sequence[str]) -> None:
        """Name the services that do exist."""
        super().__init__(f"unknown service {service}; known: {', '.join(known)}")


class BackendError(Exception):
    """The backend did not answer."""


class HealthBackend(Protocol):
    """Source of service health."""

    async def get_service_health(self, service: str, window: str) -> ServiceHealth:
        """Health of a service over the last `window`."""
        ...
