"""Who calls whom, from Tempo's service graph metrics in Prometheus."""

import asyncio
from collections.abc import Collection, Iterable
from typing import Any

from services.opsdata_mcp.backends.base import Edge, Topology
from services.opsdata_mcp.backends.prometheus import GRAPH, Prometheus, number

Pair = tuple[str, str]


def by_pair(result: Iterable[Any]) -> dict[Pair, float | None]:
    """Values of a query, by caller and called service."""
    return {
        (series["metric"]["client"], series["metric"]["server"]): number([series])
        for series in result
    }


def to_edges(
    known: list[Any],
    calls: list[Any],
    failed: list[Any],
    p99: list[Any],
    services: Collection[str],
) -> list[Edge]:
    """Join the four queries. Only services of the shop count."""
    called, failures, latency = by_pair(calls), by_pair(failed), by_pair(p99)
    edges = []
    for caller, to in sorted(by_pair(known)):
        if caller not in services or to not in services:
            continue
        pair = (caller, to)
        total, slow = called.get(pair) or 0, latency.get(pair)
        edges.append(
            Edge(
                caller=caller,
                to=to,
                calls=round(total),
                p99_ms=None if slow is None or not total else round(slow, 1),
                error_ratio=round(min((failures.get(pair) or 0) / total, 1), 3) if total else None,
            )
        )
    return edges


def neighbourhood(service: str, window: str, graph: Iterable[Edge], depth: int) -> Topology:
    """Follow the calls from a service, up and down, for `depth` steps."""
    edges = list(graph)
    used: dict[Pair, Edge] = {}

    def walk(up: bool) -> list[str]:
        """Services in one direction, nearest first."""
        seen, level = [service], {service}
        for _ in range(depth):
            step = [edge for edge in edges if (edge.to if up else edge.caller) in level]
            used.update({(edge.caller, edge.to): edge for edge in step})
            level = {edge.caller if up else edge.to for edge in step} - set(seen)
            seen += sorted(level)
        return seen[1:]

    upstream, downstream = walk(up=True), walk(up=False)
    return Topology(
        service=service,
        window=window,
        upstream=upstream,
        downstream=downstream,
        edges=list(used.values()),
    )


class PrometheusTopology:
    """TopologyBackend on Prometheus."""

    def __init__(self, prometheus: Prometheus) -> None:
        """Use one Prometheus."""
        self._prometheus = prometheus

    async def get_topology(self, service: str, depth: int, window: str) -> Topology:
        """Edges of the last hour, with the numbers of the window."""
        pair = "sum by (client, server)"
        buckets = f"rate({GRAPH}_client_seconds_bucket[{window}])"
        services, *results = await asyncio.gather(
            self._prometheus.services(),
            self._prometheus.query(f"{pair} (increase({GRAPH}_total[1h])) > 0"),
            self._prometheus.query(f"{pair} (increase({GRAPH}_total[{window}]))"),
            self._prometheus.query(f"{pair} (increase({GRAPH}_failed_total[{window}]))"),
            self._prometheus.query(
                f"1000 * histogram_quantile(0.99, sum by (client, server, le) ({buckets}))"
            ),
        )
        known, calls, failed, p99 = results
        return neighbourhood(service, window, to_edges(known, calls, failed, p99, services), depth)
