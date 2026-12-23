"""Has a service recovered? Its rollout and its requests must be fine for a minute."""

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from services.action_mcp.allowlist import NAMESPACE
from services.action_mcp.changes import DEPLOYMENTS_PATH, Cluster
from services.common.http import BackendError
from services.common.prometheus import expressions, number

WINDOW = "1m"  # short, or the fault stays in the numbers long after it is gone
INTERVAL = 10
HOLD = 60  # metrics are 20 to 40 s late, so a shorter calm can lie before the last change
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
    now = expressions(service, WINDOW, NAMESPACE)
    usual = f"quantile_over_time(0.5, ({now['rate']})[3h:5m])"
    names = ("rate", "errors", *(name for name in LIMITS if name in now))
    return {name: now[name] for name in names} | {"usual_rate": usual}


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


async def look(cluster: Cluster, prometheus: Metrics, service: str) -> Verdict:
    """Check a service once."""
    asked = queries(service)
    deployment, *results = await asyncio.gather(
        cluster.get(f"{DEPLOYMENTS_PATH}/{service}"),
        *(prometheus.query(promql) for promql in asked.values()),
    )
    metrics = summary(dict(zip(asked, map(number, results), strict=True)))
    problems = rollout_problems(deployment) + request_problems(metrics)
    return Verdict(not problems, 0, problems, metrics)


async def verify(
    cluster: Cluster,
    prometheus: Metrics,
    service: str,
    wait: float,
    sleep: Sleep = asyncio.sleep,
) -> Verdict:
    """Look every few seconds until the service has been healthy for `HOLD`, or time is up."""
    waited, healthy_since = 0, None
    while True:
        try:
            seen = await look(cluster, prometheus, service)
        except BackendError:  # one lost answer is not a verdict, but the last one counts
            if waited >= wait:
                raise
            seen = None
        healthy = seen is not None and seen.recovered
        healthy_since = (waited if healthy_since is None else healthy_since) if healthy else None
        held = healthy_since is not None and waited - healthy_since >= HOLD
        if seen is not None and (held or waited >= wait):
            problems = seen.problems
            if healthy and not held:
                problems = [f"healthy, but for less than {HOLD} s: call again"]
            return Verdict(held, waited, problems, seen.metrics)
        await sleep(INTERVAL)
        waited += INTERVAL
