"""get_topology without a cluster: walking the call graph."""

from services.opsdata_mcp.backends.base import Edge
from services.opsdata_mcp.backends.topology import neighbourhood, to_edges


def edge(caller: str, called: str) -> Edge:
    """An edge with some traffic."""
    return Edge(caller=caller, to=called, calls=10, p99_ms=5, error_ratio=0)


GRAPH = [
    edge("frontend", "checkout"),
    edge("frontend", "cart"),
    edge("checkout", "payment"),
    edge("checkout", "cart"),
    edge("cart", "valkey-cart"),
]


def test_direct_neighbours() -> None:
    """Depth 1 shows who calls the service and whom it calls."""
    result = neighbourhood("checkout", "15m", GRAPH, 1)
    assert (result.upstream, result.downstream) == (["frontend"], ["cart", "payment"])
    assert {(e.caller, e.to) for e in result.edges} == {
        ("frontend", "checkout"),
        ("checkout", "payment"),
        ("checkout", "cart"),
    }


def test_depth_follows_each_direction_only() -> None:
    """Siblings such as frontend -> cart are not on a path through checkout."""
    result = neighbourhood("checkout", "15m", GRAPH, 2)
    assert result.downstream == ["cart", "payment", "valkey-cart"]
    assert ("frontend", "cart") not in {(e.caller, e.to) for e in result.edges}


def test_cycles_end() -> None:
    """Two services that call each other."""
    result = neighbourhood("a", "15m", [edge("a", "b"), edge("b", "a")], 3)
    assert (result.upstream, result.downstream) == (["b"], ["b"])


def series(client: str, server: str, value: float) -> dict[str, object]:
    """One Prometheus result."""
    return {"metric": {"client": client, "server": server}, "value": [0, str(value)]}


def test_an_edge_that_went_silent_stays_visible() -> None:
    """S09: no more calls is the finding, so the edge must not vanish."""
    known = [series("checkout", "payment", 200), series("user", "flagd", 5)]
    [silent] = to_edges(known, [], [], [], {"checkout", "payment", "flagd"})
    assert (silent.caller, silent.to, silent.calls) == ("checkout", "payment", 0)
    assert (silent.p99_ms, silent.error_ratio) == (None, None)


def test_values_are_joined_by_edge() -> None:
    """Each number comes from its own query."""
    pair = ("checkout", "payment")
    [result] = to_edges(
        [series(*pair, 200)],
        [series(*pair, 50.2)],
        [series(*pair, 25.1)],
        [series(*pair, 812.34)],
        set(pair),
    )
    assert (result.calls, result.error_ratio, result.p99_ms) == (50, 0.5, 812.3)
