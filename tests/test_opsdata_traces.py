"""get_trace_exemplars without a cluster: finding the path that matters in a trace."""

import base64
from typing import Any

from services.opsdata_mcp.backends.tempo import exemplar, parse_trace

MS = 1_000_000


def span(
    span_id: int, parent: int, name: str, kind: str, ms: float, error: str | None = None
) -> dict[str, Any]:
    """One span as Tempo returns it."""

    def encoded(number: int) -> str:
        """Ids are base64."""
        return base64.b64encode(number.to_bytes(8)).decode()

    result: dict[str, Any] = {
        "spanId": encoded(span_id),
        "name": name,
        "kind": f"SPAN_KIND_{kind}",
        "startTimeUnixNano": "0",
        "endTimeUnixNano": str(int(ms * MS)),
    }
    if parent:
        result["parentSpanId"] = encoded(parent)
    if error is not None:
        result["status"] = {"code": "STATUS_CODE_ERROR", "message": error}
    return result


def trace(**services: list[dict[str, Any]]) -> dict[str, Any]:
    """A trace; underscores in service names become dashes."""
    return {
        "trace": {
            "resourceSpans": [
                {
                    "resource": {
                        "attributes": [
                            {
                                "key": "service.name",
                                "value": {"stringValue": name.replace("_", "-")},
                            }
                        ]
                    },
                    "scopeSpans": [{"spans": spans}],
                }
                for name, spans in services.items()
            ]
        }
    }


def test_a_slow_network_shows_between_two_services() -> None:
    """S01: checkout waits, payment is fast. The load generator is not part of the shop."""
    spans = parse_trace(
        trace(
            load_generator=[span(1, 0, "user_checkout", "INTERNAL", 9_000_000)],
            frontend=[span(2, 1, "POST /api/checkout", "SERVER", 850)],
            checkout=[
                span(3, 2, "PlaceOrder", "SERVER", 840),
                span(4, 3, "GetCart", "CLIENT", 5),
                span(5, 3, "Charge", "CLIENT", 802.5),
            ],
            payment=[span(6, 5, "Charge", "SERVER", 3.7)],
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
    spans = parse_trace(
        trace(
            checkout=[
                span(3, 0, "PlaceOrder", "SERVER", 30, "failed to charge card"),
                span(4, 3, "GetCart", "CLIENT", 25),
                span(5, 3, "Charge", "CLIENT", 4, "failed"),
            ],
            payment=[span(6, 5, "Charge", "SERVER", 1, "Invalid token")],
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
    spans = parse_trace(
        trace(
            checkout=[
                span(3, 0, "PlaceOrder", "SERVER", 5000, "no charge"),
                span(5, 3, "PaymentService/Charge", "CLIENT", 5000, "deadline exceeded"),
            ]
        )
    )
    result = exemplar("a1", spans, "3")
    assert result
    assert result.error == "checkout PaymentService/Charge: deadline exceeded"


def test_flag_streams_are_not_calls() -> None:
    """Each service holds one to flagd; it always ends with an error after ten minutes."""
    spans = parse_trace(
        trace(
            payment=[
                span(1, 0, "Charge", "SERVER", 3),
                span(2, 1, "flagd.evaluation.v2.Service/EventStream", "CLIENT", 600_000, "closed"),
            ]
        )
    )
    result = exemplar("a1", spans, "1")
    assert result
    assert (result.error, len(result.path)) == (None, 1)


def test_a_missing_span_is_no_exemplar() -> None:
    """The trace was not complete yet."""
    assert exemplar("a1", {}, "5") is None
