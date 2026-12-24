"""Has a service recovered? Its pods must be settled and its latest requests fine."""

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from services.action_mcp.allowlist import NAMESPACE
from services.action_mcp.changes import DEPLOYMENTS_PATH, Cluster
from services.common.http import BackendError
from services.common.prometheus import expressions, number

REQUESTS, PODS = "2m", "1m"  # windows; in 1m of light traffic, the first errors can get lost
INTERVAL = 10
SETTLE = 60  # metrics are 15 to 40 s late, so an earlier answer would be about the old state
MIN_TRAFFIC = 0.3  # of the usual rate; below that, callers do not get through
# Most a healthy service may have. Fixed, because "usual" adapts to a fault that lasts.
LIMITS = {
    "error_ratio": 0.05,
    "p99_ms": 500,
    "restarts": 0,
    "unready_pods": 0,
    "cpu_saturation": 0.9,
    "memory_saturation": 0.95,
}
Values = Mapping[str, float | None]
Sleep = Callable[[float], Awaitable[None]]


class Metrics(Protocol):
    """A Prometheus."""

    async def query(self, promql: str) -> list[Any]:
        """Run an instant query."""


@dataclass(frozen=True)
class Verdict:
    """The last look at a service."""

    recovered: bool
    waited_s: int
    problems: list[str]
    metrics: dict[str, float | None]


def queries(service: str) -> dict[str, str]:
    """PromQL for the values that count, and for the usual traffic."""
    requests, pods = (expressions(service, window, NAMESPACE) for window in (REQUESTS, PODS))
    asked = {name: requests[name] for name in ("rate", "errors", "p99_ms")}
    asked |= {name: pods[name] for name in LIMITS if name in pods and name not in asked}
    return asked | {"usual_rate": f"quantile_over_time(0.5, ({asked['rate']})[3h:5m])"}


def summary(values: Values) -> dict[str, float | None]:
    """The values with the errors as a share of the requests."""
    rate, errors = values["rate"], values["errors"] or 0
    shown = {"rate": rate or 0, "usual_rate": values["usual_rate"]}
    shown["error_ratio"] = min(errors / rate, 1) if rate else None
    shown |= {name: values[name] for name in LIMITS if name in values}
    return {name: None if value is None else round(value, 3) for name, value in shown.items()}


def request_problems(metrics: Values) -> list[str]:
    """What is above its limit, or missing."""
    found = [
        f"{name} is {value:g}, limit {limit:g}"
        for name, limit in LIMITS.items()
        if (value := metrics[name]) is not None and value > limit
    ]
    rate, usual = metrics["rate"] or 0, metrics["usual_rate"] or 0
    if rate < MIN_TRAFFIC * usual:
        found.append(f"rate is {rate:g} requests per second, usually {usual:g}")
    return found


def rollout_problems(deployment: Mapping[str, Any]) -> list[str]:
    """Whether all pods run the current version, by the rules of `kubectl rollout status`."""
    wanted, status = deployment["spec"]["replicas"], deployment.get("status", {})
    if status.get("observedGeneration", 0) < deployment["metadata"]["generation"]:
        return ["rollout has not started"]
    updated, ready = status.get("updatedReplicas", 0), status.get("availableReplicas", 0)
    if updated < wanted or ready < wanted or status.get("replicas", 0) > updated:
        return [f"rollout is not finished: {updated} of {wanted} pods updated, {ready} available"]
    return []


async def look(
    cluster: Cluster, prometheus: Metrics, service: str
) -> tuple[list[str], list[str], dict[str, float | None]]:
    """Check a service once: problems of the rollout, problems of the requests, and metrics."""
    asked = queries(service)
    deployment, *results = await asyncio.gather(
        cluster.get(f"{DEPLOYMENTS_PATH}/{service}"),
        *(prometheus.query(promql) for promql in asked.values()),
    )
    metrics = summary(dict(zip(asked, map(number, results), strict=True)))
    return rollout_problems(deployment), request_problems(metrics), metrics


async def verify(
    cluster: Cluster,
    prometheus: Metrics,
    service: str,
    wait: float,
    sleep: Sleep = asyncio.sleep,
) -> Verdict:
    """Look every few seconds until the pods are settled and the requests fine, or time is up."""
    waited, settled_at = 0, SETTLE
    while True:
        try:
            rollout, requests, metrics = await look(cluster, prometheus, service)
        except BackendError:  # one lost answer is not a verdict, but the last one counts
            if waited >= wait:
                raise
        else:
            if rollout:
                settled_at = waited + INTERVAL + SETTLE  # at the earliest
            recovered = not rollout and not requests and waited >= settled_at
            if recovered or waited >= wait:
                problems = rollout + requests
                if not recovered and not problems:
                    problems = [f"fine now, but the rollout is newer than {SETTLE} s: call again"]
                return Verdict(recovered, waited, problems, metrics)
        await sleep(INTERVAL)
        waited += INTERVAL
