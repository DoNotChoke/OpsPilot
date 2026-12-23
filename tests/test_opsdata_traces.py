"""get_trace_exemplars without a cluster: finding the path that matters in a trace."""

from typing import Any

from services.opsdata_mcp.backends.tempo import exemplar, parse_spans

MS = 1_000_000


def span(
    span_id: int, parent: int, name: str, kind: str, ms: float, error: str | None = None
) -> dict[str, Any]:
    """One span as a Tempo search returns it. Tempo drops leading zeros of ids."""
    values = {"kind": kind, "status": "unset" if error is None else "error"}
    values |= {"span:parentID": f"{parent:x}" if parent else "", "statusMessage": error or ""}
    return {
        "spanID": f"{span_id:x}",
        "name": name,
        "startTimeUnixNano": "0",
        "durationNanos": str(int(ms * MS)),
        "attributes": [{"key": k, "value": {"stringValue": v}} for k, v in values.items()],
    }


def trace(**services: list[dict[str, Any]]) -> dict[str, Any]:
    """A trace; underscores in service names become dashes."""
    spans = []
    for name, group in services.items():
        value = {"stringValue": name.replace("_", "-")}
        for one in group:
            one["attributes"].append({"key": "service.name", "value": value})
            spans.append(one)
    return {"traceID": "a1", "spanSet": {"spans": spans}}


def test_a_slow_network_shows_between_two_services() -> None:
    """S01: checkout waits, payment is fast. The load generator is not part of the shop."""
    spans = parse_spans(
        trace(
            load_generator=[span(1, 0, "user_checkout", "internal", 9_000_000)],
            frontend=[span(2, 1, "POST /api/checkout", "server", 850)],
            checkout=[
                span(3, 2, "PlaceOrder", "server", 840),
                span(4, 3, "GetCart", "client", 5),
                span(5, 3, "Charge", "client", 802.5),
            ],
            payment=[span(6, 5, "Charge", "server", 3.7)],
        )
    )
    result = exemplar("a1", spans, "5")
    assert result
    assert (result.trace_id, result.root_span) == ("a1".zfill(32), "frontend POST /api/checkout")
    assert (result.duration_ms, result.error) == (850, None)
    assert [(hop.service, hop.duration_ms, hop.waited_ms) for hop in result.path] == [
        ("frontend", 850, None),
        ("checkout", 840, 850),
        ("payment", 3.7, 802.5),
    ]


def test_the_path_ends_at_the_deepest_error() -> None:
    """Asked about checkout, but payment failed."""
    spans = parse_spans(
        trace(
            checkout=[
                span(3, 0, "PlaceOrder", "server", 30, "failed to charge card"),
                span(4, 3, "GetCart", "client", 25),
                span(5, 3, "Charge", "client", 4, "failed"),
            ],
            payment=[span(6, 5, "Charge", "server", 1, "Invalid token")],
        )
    )
    result = exemplar("a1", spans, "3")
    assert result
    assert result.error == "payment Charge: Invalid token"
    assert [(hop.service, hop.error) for hop in result.path] == [
        ("checkout", True),
        ("payment", True),
    ]


def test_a_call_that_never_arrived() -> None:
    """S09: only the caller knows."""
    spans = parse_spans(
        trace(
            checkout=[
                span(3, 0, "PlaceOrder", "server", 5000, "no charge"),
                span(5, 3, "PaymentService/Charge", "client", 5000, "deadline exceeded"),
            ]
        )
    )
    result = exemplar("a1", spans, "3")
    assert result
    assert result.error == "checkout PaymentService/Charge: deadline exceeded"


def test_flag_streams_are_not_calls() -> None:
    """Each service holds one to flagd; it always ends with an error after ten minutes."""
    spans = parse_spans(
        trace(
            payment=[
                span(1, 0, "Charge", "server", 3),
                span(2, 1, "flagd.evaluation.v2.Service/EventStream", "client", 600_000, "closed"),
            ]
        )
    )
    result = exemplar("a1", spans, "1")
    assert result
    assert (result.error, len(result.path)) == (None, 1)


def test_a_missing_span_is_no_exemplar() -> None:
    """The trace was not complete yet."""
    assert exemplar("a1", {}, "5") is None
