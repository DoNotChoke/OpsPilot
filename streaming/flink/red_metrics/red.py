"""RED per service and minute: which spans count, when a minute is told, and what it says.

Only plain Python, so that it can be tested without Flink. Whether a span counts depends on nothing
but the span and the time at which Kafka got it. So a job that reads the same messages again, faster
or after a crash, finds the same numbers.
"""

import json
from collections.abc import Collection
from typing import NamedTuple

from services.common.contracts import problem

TOPIC = "otel.spans"
SMOKE = "opspilot-smoke"  # what `make kafka-smoke` sends
MINUTE = 60_000  # all times are in ms
FIRST = 15_000  # after the end of a minute it is told; nearly all spans have come by then
LATE = 120_000  # after the end of a minute it is closed, as in the features of Spark
SERVER, ERROR = 2, 2  # numbers of OTLP


class Span(NamedTuple):
    """A request that a service answered."""

    service: str
    minute: int  # start of the minute in which it began
    id: str  # copies have the same
    ms: float
    failed: bool


class Red(NamedTuple):
    """Rate, errors and duration of a service in one minute."""

    requests: int
    errors: int
    p50_ms: float
    p95_ms: float
    p99_ms: float


def read(message: str, came: int) -> tuple[list[Span], str | None]:
    """The spans of a message that count, and why it has to go to the dead letters, if it has to."""
    if found := problem(TOPIC, message):
        return [], found
    spans, late, early = [], [], []
    for part in json.loads(message)["resourceSpans"]:
        names = {a["key"]: a.get("value", {}) for a in part["resource"]["attributes"]}
        service = names["service.name"]["stringValue"]
        for each in (span for scope in part["scopeSpans"] for span in scope["spans"]):
            if each.get("kind") != SERVER or service == SMOKE:
                continue
            start, end = int(each["startTimeUnixNano"]), int(each["endTimeUnixNano"])
            minute = start // 1_000_000 // MINUTE * MINUTE
            failed = each.get("status", {}).get("code") == ERROR
            span = Span(
                service, minute, each["traceId"] + each["spanId"], (end - start) / 1e6, failed
            )
            if came > minute + MINUTE + LATE:
                late.append(span)
            elif came < minute - LATE:
                early.append(span)
            else:
                spans.append(span)
    return spans, _refused(late, early, came)


def _refused(late: list[Span], early: list[Span], came: int) -> str | None:
    """The reason for spans that do not count, with the worst of them."""
    if late:
        worst = min(late, key=lambda span: span.minute)
        behind = (came - worst.minute - MINUTE) // 1000
        return f"late: {len(late)} spans, of {worst.service} {behind} s after the end of the minute"
    if early:
        return f"early: {len(early)} spans, of {early[0].service}, whose clock is ahead"
    return None


def percentile(ordered: list[float], share: float) -> float:
    """The same as `percentile` of Spark: between two values it takes a part of both."""
    place = (len(ordered) - 1) * share
    low = int(place)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (place - low)


def red(spans: Collection[tuple[float, bool]]) -> Red:
    """The numbers of a minute from duration and failure of each request."""
    ordered = sorted(ms for ms, _ in spans)
    p50, p95, p99 = (percentile(ordered, share) for share in (0.5, 0.95, 0.99))
    return Red(len(ordered), sum(failed for _, failed in spans), p50, p95, p99)
