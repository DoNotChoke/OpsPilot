"""Service health from Prometheus: Tempo's service graph, kube-state-metrics and cAdvisor."""

import asyncio
import math
from collections.abc import Mapping
from typing import Any

import httpx2
from opentelemetry import trace

from services.opsdata_mcp.backends.base import (
    BackendError,
    ServiceHealth,
    Signal,
    UnknownServiceError,
)

Values = Mapping[str, float | None]
GRAPH = "traces_service_graph_request"
BASELINE = "1h"
# Changes smaller than this are noise, in the unit of the signal.
NOISE: dict[Signal, float] = {
    "rate": 0.05,
    "error_ratio": 0.01,
    "p99_ms": 50,
    "restarts": 0.5,
    "unready_pods": 0.5,
    "cpu_saturation": 0.1,
    "memory_saturation": 0.1,
}
tracer = trace.get_tracer(__name__)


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


def usual_value(promql: str, window: str) -> str:
    """Median of a value over the hour before the window, so a short fault does not count."""
    return f"quantile_over_time(0.5, ({promql})[{BASELINE}:5m] offset {window})"


def number(result: list[Any]) -> float | None:
    """Value of a one-series result; None when it is missing, NaN or infinite."""
    value = float(result[0]["value"][1]) if result else math.nan
    return value if math.isfinite(value) else None


def signals(values: Values) -> dict[Signal, float | None]:
    """The signals that can be anomalous."""
    rate, errors = values["rate"], values["errors"] or 0
    return {
        "rate": rate,
        "error_ratio": min(errors / rate, 1) if rate else None,
        "p99_ms": values["p99_ms"],
        "restarts": values["restarts"] or 0,
        "unready_pods": values["unready_pods"] or 0,
        "cpu_saturation": values["cpu_saturation"],
        "memory_saturation": values["memory_saturation"],
    }


def excess(value: float, normal: float, noise: float) -> float:
    """How far a value is above normal: 0 within the noise, 0.5 at twice normal, up to 1."""
    return max(0.0, 1 - (normal + noise) / value) if value > 0 else 0.0


def anomaly(now: Values, before: Values) -> tuple[float, Signal | None]:
    """The most unusual signal and its score between 0 and 1."""
    current, normal = signals(now), signals(before)
    scores: dict[Signal, float] = {}
    for name, noise in NOISE.items():
        value, usual = current[name], normal[name]
        if name == "rate":  # lost traffic is suspicious, more traffic is not
            scores[name] = excess(usual or 0, value or 0, noise)
        elif value is not None and (usual is not None or name == "error_ratio"):
            scores[name] = excess(value, usual or 0, noise)
    worst = max(scores, key=lambda name: scores[name])
    score = round(scores[worst], 2)
    return score, worst if score else None


def summarize(service: str, window: str, now: Values, before: Values) -> ServiceHealth:
    """Turn the raw values of the window and of the hour before into the tool's answer."""

    def rounded(value: float | None, digits: int) -> float | None:
        """Fewer digits are fewer tokens."""
        return None if value is None else round(value, digits)

    current = signals(now)
    score, signal = anomaly(now, before)
    return ServiceHealth(
        service=service,
        window=window,
        rate=round(now["rate"] or 0, 3),
        error_ratio=rounded(current["error_ratio"], 3),
        p50_ms=rounded(now["p50_ms"], 1),
        p99_ms=rounded(now["p99_ms"], 1),
        server_p99_ms=rounded(now["server_p99_ms"], 1),
        restarts=round(now["restarts"] or 0),
        unready_pods=round(now["unready_pods"] or 0),
        cpu_saturation=rounded(now["cpu_saturation"], 2),
        memory_saturation=rounded(now["memory_saturation"], 2),
        anomaly_score=score,
        anomaly_signal=signal,
    )


class PrometheusHealth:
    """HealthBackend on the Prometheus HTTP API."""

    def __init__(self, url: str, namespace: str, timeout: float = 5) -> None:
        """Connect to one Prometheus and watch one namespace."""
        self._http = httpx2.AsyncClient(base_url=url, timeout=timeout)
        self._namespace = namespace

    async def query(self, promql: str) -> list[Any]:
        """Run an instant query."""
        with tracer.start_as_current_span("prometheus query", attributes={"db.query.text": promql}):
            try:
                response = await self._http.get("/api/v1/query", params={"query": promql})
                response.raise_for_status()
            except httpx2.HTTPError as err:
                raise BackendError(f"Prometheus did not answer: {type(err).__name__}") from err
            result: list[Any] = response.json()["data"]["result"]
            return result

    async def get_service_health(self, service: str, window: str) -> ServiceHealth:
        """Compare the window with the hour before it."""
        containers = f'kube_pod_container_info{{namespace="{self._namespace}"}}'
        now = expressions(service, window, self._namespace)
        before = {name: usual_value(promql, window) for name, promql in now.items()}
        found, *results = await asyncio.gather(
            self.query(f"count by (container) ({containers})"),
            *(self.query(promql) for promql in [*now.values(), *before.values()]),
        )
        known = sorted(series["metric"]["container"] for series in found)
        if service not in known:
            raise UnknownServiceError(service, known)
        numbers = [number(result) for result in results]
        return summarize(
            service,
            window,
            dict(zip(now, numbers[: len(now)], strict=True)),
            dict(zip(before, numbers[len(now) :], strict=True)),
        )
