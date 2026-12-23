"""Prometheus, and what it knows about a service: traffic, errors, latency, pods and resources."""

import math
from typing import Any

from services.common.http import HttpSource

GRAPH = "traces_service_graph_request"


class Prometheus:
    """The Prometheus HTTP API, and the services it knows."""

    def __init__(self, url: str, namespace: str) -> None:
        """Watch one namespace."""
        self.namespace = namespace
        self._http = HttpSource("Prometheus", url)

    async def query(self, promql: str) -> list[Any]:
        """Run an instant query."""
        answer = await self._http.get("/api/v1/query", {"query": promql})
        result: list[Any] = answer["data"]["result"]
        return result

    async def services(self) -> list[str]:
        """Containers of the namespace; in the shop they are named like their service."""
        selector = f'{{namespace="{self.namespace}"}}'
        found = await self.query(f"count by (container) (kube_pod_container_info{selector})")
        return sorted(series["metric"]["container"] for series in found)


def expressions(service: str, window: str, namespace: str) -> dict[str, str]:
    """PromQL for each value over the last `window`."""
    span = f"[{window}]"
    called = f'{{server="{service}"}}'
    pod = f'namespace="{namespace}",container="{service}"'
    restarts = f"kube_pod_container_status_restarts_total{{{pod}}}"
    limit = f"max(kube_pod_container_resource_limits{{{pod},resource="

    def quantile(q: float, side: str) -> str:
        """Milliseconds from the histogram of the client or the server side."""
        rate = f"sum by (le) (rate({GRAPH}_{side}_seconds_bucket{called}{span}))"
        return f"1000 * histogram_quantile({q}, {rate})"

    return {
        "rate": f"sum(rate({GRAPH}_total{called}{span}))",
        "errors": f"sum(rate({GRAPH}_failed_total{called}{span})) or vector(0)",
        "p50_ms": quantile(0.5, "client"),
        "p99_ms": quantile(0.99, "client"),
        "server_p99_ms": quantile(0.99, "server"),
        "restarts": f"sum(max_over_time({restarts}{span}) - min_over_time({restarts}{span}))",
        "unready_pods": f"sum(kube_pod_container_status_ready{{{pod}}} == bool 0)",
        "cpu_saturation": (
            f"max(max_over_time(rate(container_cpu_usage_seconds_total{{{pod}}}[2m])[{window}:1m]))"
            f' / {limit}"cpu"}})'
        ),
        "memory_saturation": (
            f"max(max_over_time(container_memory_working_set_bytes{{{pod}}}{span}))"
            f' / {limit}"memory"}})'
        ),
    }


def number(result: list[Any]) -> float | None:
    """Value of a one-series result; None when it is missing, NaN or infinite."""
    value = float(result[0]["value"][1]) if result else math.nan
    return value if math.isfinite(value) else None
