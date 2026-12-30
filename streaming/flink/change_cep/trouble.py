"""When trouble begins at a service, by the definition of `in_trouble` in contracts/features/.

Only plain Python, so that it can be tested without Flink and next to Spark. What comes after what
is not decided here, but by the pattern in job.py.
"""

import json
import re
from collections.abc import Iterator
from datetime import datetime
from typing import Any, NamedTuple
from urllib.parse import urlsplit

from services.common.contracts import problem
from services.common.requests import is_request
from streaming.flink.otlp import MINUTE, SMOKE, attributes, known, nanos, parts

SPANS, METRICS, CHANGES = "otel.spans", "otel.metrics", "change.events"
SERVER, CLIENT, PRODUCER, ERROR = 2, 3, 4, 2  # numbers of OTLP
KINDS = ("deploy", "config", "scale")  # a flag names no service
GAUGES = {
    "k8s.deployment.desired": "desired",
    "k8s.deployment.available": "available",
    "k8s.container.ready": "ready",
}
FEW, SHARE = 2, 0.05  # so many and more than this share of the requests must fail
TOGETHER = 5  # minutes that are looked at together
# What Kubernetes puts after the name of a Deployment, as `SUFFIX` in lakehouse/spark/silver.py.
LETTERS = "[bcdfghjklmnpqrstvwxz2456789]"
SUFFIX = re.compile(f"-{LETTERS}{{6,10}}(-{LETTERS}{{5}})?$")
RPC = re.compile(r"^oteldemo\.(.+)Service$")


class Sign(NamedTuple):
    """Something about a service that can be a part of trouble, or a change of it."""

    service: str
    what: str  # in, asked, desired, available, ready or change
    id: str  # copies have the same; the text of a change
    failed: bool
    number: float | None
    known_ms: int


class Counts(NamedTuple):
    """All signs of a service in one minute."""

    requests: int = 0
    failed: int = 0
    asked: int = 0  # by others, seen from their side
    asked_failed: int = 0
    desired: float | None = None
    available: float | None = None
    least_ready: float | None = None  # 0 if a container is not ready


class Event(NamedTuple):
    """What the pattern looks at."""

    what: str  # change or trouble
    at_ms: int
    detail: str


class Seen(NamedTuple):
    """What is kept of a service from one minute to the next."""

    last: int
    in_trouble: bool
    minutes: dict[int, Counts]


def target(names: dict[str, str | None]) -> str | None:
    """How a caller names the other side, as `TARGET` in lakehouse/spark/calls.py."""
    if (cluster := names.get("upstream_cluster.name")) is not None:
        return cluster
    if (rpc := names.get("rpc.service")) is not None:
        found = RPC.search(rpc)
        return re.sub("(?<=[a-z])(?=[A-Z])", "-", found[1]).lower() if found else None
    if (address := names.get("server.address")) is not None:
        return address
    return urlsplit(names.get("http.url") or "").hostname


def _spans(message: dict[str, Any], came: int) -> Iterator[Sign]:
    """What requests say about the service that answered, and about the one that was asked."""
    for names, span in parts(message, "Spans", "spans"):
        kind, service = span.get("kind"), names.get("service.name")
        at = known(came, nanos(span["endTimeUnixNano"]))
        if at is None or service == SMOKE or not is_request(span["name"]):
            continue
        name = span["traceId"] + span["spanId"]
        failed = (span.get("status") or {}).get("code") == ERROR
        if kind == SERVER and service:
            yield Sign(service, "in", name, failed, None, at)
        elif kind in (CLIENT, PRODUCER) and (asked := target(attributes(span))):
            yield Sign(asked, "asked", name, failed, None, at)


def _metrics(message: dict[str, Any], came: int) -> Iterator[Sign]:
    """How many pods a service should have, how many it has, and whether they are ready."""
    for names, metric in parts(message, "Metrics", "metrics"):
        if (what := GAUGES.get(metric["name"])) is None:
            continue
        pod = names.get("k8s.pod.name") or names.get("k8s.replicaset.name")
        given = ("service.name", "k8s.container.name", "k8s.deployment.name")
        service = next((names[key] for key in given if names.get(key)), None)
        service = service or (SUFFIX.sub("", pod) if pod else None)
        for point in (metric.get("gauge") or metric.get("sum") or {}).get("dataPoints") or ():
            at = known(came, nanos(point.get("timeUnixNano")))
            value = point.get("asDouble", point.get("asInt"))
            if service and service != SMOKE and at is not None and value is not None:
                yield Sign(service, what, "", False, float(value), at)


def _change(change: dict[str, str], came: int, over_ns: int) -> Iterator[Sign]:
    """A change of a service."""
    at = known(came, over_ns)
    if change["kind"] in KINDS and change["target"] != SMOKE and at is not None:
        yield Sign(
            change["target"], "change", f"{change['kind']}: {change['detail']}", False, None, at
        )


def read(topic: str, message: str, came: int) -> tuple[list[Sign], str | None]:
    """The signs in a message, and why it has to go to the dead letters, if it has to."""
    if found := problem(topic, message):
        return [], None if topic == SPANS else found  # red_metrics keeps the broken spans
    parsed = json.loads(message)
    if topic == CHANGES:
        moment = datetime.fromisoformat(parsed["ts"])
        return list(_change(parsed, came, round(moment.timestamp() * 1000) * 1_000_000)), None
    return list((_spans if topic == SPANS else _metrics)(parsed, came)), None


def _many(failed: int, all_: int) -> bool:
    """More than a few and more than 5%, as in the alert for errors."""
    return failed >= FEW and all_ > 0 and failed / all_ > SHARE


def _down(counts: Counts) -> bool:
    """A pod is missing or not ready."""
    wanted, there = counts.desired, counts.available
    missing = wanted is not None and there is not None and wanted > there
    return missing or (counts.least_ready is not None and counts.least_ready < 1)


def in_trouble(minutes: dict[int, Counts], minute: int) -> bool:
    """Whether a service is in trouble at the end of a minute."""
    lately = [found for at, found in minutes.items() if 0 <= minute - at < TOGETHER * MINUTE]
    if _many(sum(c.failed for c in lately), sum(c.requests for c in lately)):
        return True
    if _many(sum(c.asked_failed for c in lately), sum(c.asked for c in lately)):
        return True
    return all(_down(minutes.get(at, Counts())) for at in (minute, minute - MINUTE))


def step(seen: Seen | None, minute: int, counts: Counts) -> tuple[Seen, list[int]]:
    """Go on to a minute, also over some without a sign. Gives the times at which trouble began."""
    last, was, minutes = seen or Seen(minute - MINUTE, False, {})
    minutes = {at: c for at, c in minutes.items() if last - at < TOGETHER * MINUTE}
    minutes[minute] = counts
    began = []
    for at in (*range(last + MINUTE, min(minute, last + (TOGETHER + 1) * MINUTE), MINUTE), minute):
        now = in_trouble({m: c for m, c in minutes.items() if m <= at}, at)
        if now and not was:
            began.append(at + MINUTE)
        was = now
    return Seen(minute, was, minutes), began
