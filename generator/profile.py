"""What the healthy shop looks like, measured once from the messages that Kafka holds.

A trace is kept as a whole: which call starts which, when, and for how long. So the latencies of
services that depend on each other stay related in the generated data.
"""

import gzip
import json
import math
import re
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator, Sequence
from datetime import datetime, timedelta
from pathlib import Path
from random import Random
from typing import Any, NamedTuple, Self

from pydantic import BaseModel, ConfigDict

Message = dict[str, Any]

OURS = {"change-publisher"}  # not part of the shop
SHAPES = 250  # example traces per kind of request
TRIES, ROUNDS = 40, 2  # how long to look for examples with the right latencies
TAIL = (0.5, 0.98, 0.985, 0.99, 0.993, 0.996)  # which latencies those are
WEIGHTS = (4, 1, 1, 8, 1, 1)  # and how much each counts; p50 and p99 are what is compared
FAR = 1_000_000  # us between a call and its caller that only a wrong clock explains
STEPS = 20  # a metric is kept as this many equal steps of its distribution
METRICS = {
    "container.cpu.usage",
    "container.memory.working_set",
    "k8s.container.memory_limit",
    "k8s.container.ready",
    "k8s.container.restarts",
    "k8s.deployment.available",
    "k8s.deployment.desired",
}
SPAN_TIMES = {"traceId", "spanId", "parentSpanId", "startTimeUnixNano", "endTimeUnixNano"}
LOG_TIMES = {"traceId", "spanId", "timeUnixNano", "observedTimeUnixNano"}
UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
# Other values that belong to one request: when it came, how long it took, from which port.
CHANGING = [
    (re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z"), "<time>"),
    (re.compile(r'\b\d+ \d+(?= \\"-\\" \\"python)'), "<ms> <ms>"),  # access log of the proxy
    (re.compile(r"(?<= in )\d+(?= ms\b)"), "<ms>"),
    (re.compile(r"(?<=\d\.\d:)[3-6]\d{4}\b|(?<=\d\.\d\d:)[3-6]\d{4}\b"), "<port>"),
    (re.compile(r'(?<="network\.peer\.port", "value": \{"intValue": ")\d+'), "<port>"),
]


class Part(BaseModel):
    """Base of everything in the file."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class Service(Part):
    """Calls that enter a service from outside: how many, and how long they take."""

    per_minute: float
    p50_ms: float
    p99_ms: float


class Template(Part):
    """The fields of a span or log that do not change, with places for ids and times."""

    service: str
    scope: dict[str, Any]
    fields: dict[str, Any]


class Shape(Part):
    """One trace. A span is [template, parent or -1, start, length]; a log is
    [template, span, start]. Times in us, starts count from the start of the trace."""

    spans: list[tuple[int, int, int, int]]
    logs: list[tuple[int, int, int]]


class Group(Part):
    """All traces that begin with the same span, and examples of them."""

    service: str
    name: str
    per_minute: float
    shapes: list[Shape]


class Metric(Part):
    """One gauge: its distribution in equal steps from the smallest to the largest value."""

    name: str
    unit: str
    integer: bool
    steps: list[float]


class Source(Part):
    """Something with metrics: a container or a deployment, as one receiver sees it."""

    resource: dict[str, Any]
    scope: dict[str, Any]
    metrics: list[Metric]


class Profile(Part):
    """The whole file."""

    start: datetime
    minutes: int
    services: dict[str, Service]
    resources: dict[str, dict[str, Any]]
    spans: list[Template]
    logs: list[Template]
    groups: list[Group]
    sources: list[Source]

    def save(self, path: Path) -> None:
        """Write it packed: as plain text it would have ten times the size."""
        text = json.dumps(self.model_dump(mode="json"), separators=(",", ":"))
        path.write_bytes(gzip.compress(text.encode(), mtime=0))

    @classmethod
    def load(cls, path: Path) -> Self:
        """Read it."""
        return cls.model_validate_json(gzip.decompress(path.read_bytes()))


def _us(ns: int) -> int:
    """Nanoseconds as microseconds."""
    return round(ns / 1000)


class Seen(NamedTuple):
    """One span with what surrounds it in the message."""

    service: str
    resource: dict[str, Any]
    scope: dict[str, Any]
    span: dict[str, Any]

    @property
    def start(self) -> int:
        """Start in ns."""
        return int(self.span["startTimeUnixNano"])

    @property
    def length(self) -> int:
        """Duration in ns."""
        return int(self.span["endTimeUnixNano"]) - self.start


def attribute(resource: dict[str, Any], key: str) -> str | None:
    """Text value of a resource attribute."""
    for item in resource.get("attributes", []):
        if item["key"] == key:
            return str(next(iter(item.get("value", {"": ""}).values()), ""))
    return None


def _spans(messages: Iterable[Message]) -> Iterator[Seen]:
    """All spans of OTLP messages."""
    for message in messages:
        for part in message["resourceSpans"]:
            service = attribute(part["resource"], "service.name") or ""
            for scoped in part["scopeSpans"]:
                for span in scoped["spans"]:
                    yield Seen(service, part["resource"], scoped.get("scope", {}), span)


def _traces(messages: Iterable[Message]) -> dict[str, list[Seen]]:
    """Complete traces with the root first; the collector splits them over several messages."""
    found: dict[str, list[Seen]] = defaultdict(list)
    for seen in _spans(messages):
        found[seen.span["traceId"]].append(seen)
    complete = {}
    for trace, spans in found.items():
        ids = {s.span["spanId"] for s in spans}
        roots = [s for s in spans if not s.span.get("parentSpanId")]
        parents = {s.span["parentSpanId"] for s in spans if s.span.get("parentSpanId")}
        if len(roots) == 1 and parents <= ids:
            rest = sorted((s for s in spans if s is not roots[0]), key=lambda s: s.start)
            complete[trace] = [*roots, *rest]
    return complete


def percentile(ordered: Sequence[float], share: float) -> float:
    """Value below which this share of a sorted list lies, between two values if needed."""
    place = share * (len(ordered) - 1)
    low = int(place)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (place - low)


def entries(spans: Sequence[Seen]) -> list[tuple[str, float]]:
    """Service and duration in ms of every span whose caller is another service."""
    services = {s.span["spanId"]: s.service for s in spans}
    return [
        (seen.service, seen.length / 1e6)
        for seen in spans
        if services.get(seen.span.get("parentSpanId", "")) != seen.service
    ]


def calls(messages: Iterable[Message]) -> dict[str, list[float]]:
    """Durations in ms of the calls that enter each service; for real and generated messages."""
    found: dict[str, list[float]] = defaultdict(list)
    for spans in _traces(messages).values():
        for service, length in entries(spans):
            found[service].append(length)
    return found


def summary(found: dict[str, list[float]], minutes: float) -> dict[str, Service]:
    """Rate and latency per service."""
    result = {}
    for service, values in sorted(found.items()):
        ordered = sorted(values)
        p50, p99 = percentile(ordered, 0.5), percentile(ordered, 0.99)
        result[service] = Service(per_minute=len(values) / minutes, p50_ms=p50, p99_ms=p99)
    return result


class _Templates:
    """Collects templates and gives equal ones the same number."""

    def __init__(self) -> None:
        """Empty."""
        self.items: list[Template] = []
        self._known: dict[str, int] = {}

    def number(self, service: str, scope: dict[str, Any], text: str) -> int:
        """Number of a template; its fields come as JSON with the places already marked."""
        key = json.dumps([service, scope, text])
        if key not in self._known:
            self._known[key] = len(self.items)
            self.items.append(Template(service=service, scope=scope, fields=json.loads(text)))
        return self._known[key]


def _marker(trace: str) -> Callable[[dict[str, Any], set[str], str], str]:
    """Replaces the ids of one trace by places; the same id always gets the same place."""
    places: dict[str, str] = {}

    def mark(fields: dict[str, Any], leave_out: set[str], span: str) -> str:
        """JSON of the fields that stay, without ids and times."""
        text = json.dumps({k: v for k, v in fields.items() if k not in leave_out | {"events"}})
        text = text.replace(trace, "<trace>").replace(span, "<span>")
        for pattern, place in CHANGING:
            text = pattern.sub(place, text)
        return UUID.sub(lambda m: places.setdefault(m[0], f"<uuid:{len(places)}>"), text)

    return mark


def _records(messages: Iterable[Message]) -> dict[str, list[tuple[str, dict[str, Any], Any]]]:
    """Logs by the trace they belong to: service, scope and record."""
    found = defaultdict(list)
    for message in messages:
        for part in message["resourceLogs"]:
            service = attribute(part["resource"], "service.name") or ""
            for scoped in part["scopeLogs"]:
                for record in scoped["logRecords"]:
                    if trace := record.get("traceId"):
                        found[trace].append((service, scoped.get("scope", {}), record))
    return found


def _sources(messages: Iterable[Message]) -> list[Source]:
    """The metrics that jobs use, per container and deployment of the shop."""
    resources: dict[tuple[str, str], dict[str, Any]] = {}
    scopes: dict[tuple[str, str], dict[str, Any]] = {}
    values: dict[tuple[str, str], dict[tuple[str, str, bool], list[float]]] = {}
    for message in messages:
        for part in message["resourceMetrics"]:
            place = part["resource"]
            name = attribute(place, "k8s.container.name") or attribute(place, "k8s.deployment.name")
            if name is None or attribute(place, "k8s.namespace.name") != "shop":
                continue
            for scoped in part["scopeMetrics"]:
                for metric in scoped["metrics"]:
                    if metric["name"] not in METRICS or "gauge" not in metric:
                        continue
                    kind = "k8s.container.name" if "container" in metric["name"] else "deployment"
                    source = (name, f"{kind} {scoped.get('scope', {}).get('name')}")
                    # the last one: a restarted container has a new id
                    resources[source] = {"attributes": place["attributes"]}
                    scopes[source] = scoped.get("scope", {})
                    for point in metric["gauge"]["dataPoints"]:
                        whole = "asInt" in point
                        key = (metric["name"], metric.get("unit", ""), whole)
                        value = float(point["asInt"] if whole else point["asDouble"])
                        values.setdefault(source, {}).setdefault(key, []).append(value)
    found = []
    for source in sorted(values):
        metrics = []
        for (name, unit, whole), seen in sorted(values[source].items()):
            seen.sort()
            steps = [percentile(seen, n / STEPS) for n in range(STEPS + 1)]
            steps = steps[:1] if steps[0] == steps[-1] else steps
            metrics.append(Metric(name=name, unit=unit, integer=whole, steps=steps))
        found.append(Source(resource=resources[source], scope=scopes[source], metrics=metrics))
    return found


def _spread[T](items: Sequence[T], count: int, rng: Random) -> list[T]:
    """This many items, one from each of equal parts of the list, so that no part is left out."""
    if len(items) <= count:
        return list(items)
    return [items[int((n + rng.random()) * len(items) / count)] for n in range(count)]


def weighted(rows: list[tuple[float, float]]) -> list[float]:
    """The values below which each share of `TAIL` lies, if values count differently.

    Each value sits in the middle of its weight; between two values the line is straight.
    """
    rows.sort()
    total, below = sum(weight for _, weight in rows), 0.0
    last, last_place = rows[0][0], 0.0
    found: list[float] = []
    for value, weight in rows:
        place = (below + weight / 2) / total
        while len(found) < len(TAIL) and TAIL[len(found)] <= place:
            step = (TAIL[len(found)] - last_place) / (place - last_place)
            found.append(last + (value - last) * step)
        last, last_place, below = value, place, below + weight
    return found + [last] * (len(TAIL) - len(found))


def _choose(
    groups: Sequence[Sequence[str]], lengths: dict[str, list[tuple[str, float]]], count: int
) -> list[list[str]]:
    """Examples per group whose latencies are close to those of all traces together.

    A service with few calls has only a handful above its p99, and they must not get lost. So
    each group in turn tries other examples and keeps those that fit better.
    """

    def latencies(chosen: Sequence[Sequence[str]]) -> dict[str, list[float]]:
        """The tail per service if each group counts as often as it was seen."""
        rows: dict[str, list[tuple[float, float]]] = defaultdict(list)
        for members, examples in zip(groups, chosen, strict=True):
            for trace in examples:
                for service, length in lengths[trace]:
                    rows[service].append((length, len(members) / len(examples)))
        return {service: weighted(found) for service, found in rows.items()}

    def error(chosen: Sequence[Sequence[str]]) -> float:
        """Distance from the measured latencies, as the weighted sum of squared ratios."""
        found = latencies(chosen)
        return sum(
            weight * math.log(max(ours, 1e-6) / max(real, 1e-6)) ** 2
            for service, wanted in goal.items()
            for ours, real, weight in zip(
                found.get(service, [0.0] * len(TAIL)), wanted, WEIGHTS, strict=True
            )
        )

    rng = Random(0)
    best = [_spread(members, count, rng) for members in groups]
    large = [n for n, members in enumerate(groups) if len(members) > count]
    if not large:
        return best
    goal = latencies(groups)
    smallest = error(best)
    for number in large * ROUNDS:
        for _ in range(TRIES):
            other = [
                *best[:number],
                _spread(groups[number], count, rng),
                *best[number + 1 :],
            ]
            if (now := error(other)) < smallest:
                best, smallest = other, now
    return best


def aligned(shape: Shape, templates: Sequence[Template]) -> Shape:
    """The trace as if all services had the same clock.

    A runtime that does not notice that the machine slept is wrong by minutes: `quote` was. A
    call that lies far outside of its caller is moved into the middle of it.
    """
    moved = [row[2] for row in shape.spans]
    children: dict[int, list[int]] = defaultdict(list)
    for n, row in enumerate(shape.spans):
        children[row[1]].append(n)
    waiting = [0]
    while waiting:
        parent = waiting.pop()
        number, _, first, length = shape.spans[parent]
        for child in children[parent]:
            below, _, start, took = shape.spans[child]
            if templates[below].service == templates[number].service:
                moved[child] = start + moved[parent] - first
            elif not moved[parent] - FAR <= start <= moved[parent] + length + FAR:
                moved[child] = moved[parent] + (length - took) // 2
            waiting.append(child)
    rows = [(row[0], row[1], start, row[3]) for row, start in zip(shape.spans, moved, strict=True)]
    return Shape(spans=rows, logs=shape.logs)  # logs have the time of the system


def measure(
    spans: Iterable[Message],
    logs: Iterable[Message],
    metrics: Iterable[Message],
    start: datetime,
    minutes: int,
    shapes: int = SHAPES,
) -> Profile:
    """Describe the traces that began in these minutes, with their logs and the metrics."""
    begin = int(start.timestamp()) * 1_000_000_000
    end = begin + int(timedelta(minutes=minutes).total_seconds()) * 1_000_000_000
    traces = {
        trace: found
        for trace, found in _traces(spans).items()
        if begin <= found[0].start < end and found[0].service not in OURS
    }
    records = _records(logs)
    by_root: dict[tuple[str, str], list[str]] = defaultdict(list)
    for trace, found in traces.items():
        by_root[found[0].service, found[0].span["name"]].append(trace)

    span_templates, log_templates = _Templates(), _Templates()
    resources: dict[str, dict[str, Any]] = {}

    def shape(trace: str) -> Shape:
        """One example trace, with its ids taken out."""
        found, mark = traces[trace], _marker(trace)
        places = {seen.span["spanId"]: n for n, seen in enumerate(found)}
        first, rows, lines = found[0].start, [], []
        for seen in found:
            resources[seen.service] = {"attributes": seen.resource["attributes"]}
            text = mark(seen.span, SPAN_TIMES, seen.span["spanId"])
            number = span_templates.number(seen.service, seen.scope, text)
            parent = places.get(seen.span.get("parentSpanId", ""), -1)
            rows.append((number, parent, _us(seen.start - first), _us(seen.length)))
        for service, scope, record in records.get(trace, []):
            if record.get("spanId") in places:
                moment = int(record.get("timeUnixNano") or record["observedTimeUnixNano"])
                number = log_templates.number(
                    service, scope, mark(record, LOG_TIMES, record["spanId"])
                )
                lines.append((number, places[record["spanId"]], _us(moment - first)))
        return aligned(Shape(spans=rows, logs=lines), span_templates.items)

    names = sorted(by_root)
    grouped = [sorted(by_root[n], key=lambda t: (traces[t][0].length, t)) for n in names]
    lengths = {trace: entries(found) for trace, found in traces.items()}
    chosen = _choose(grouped, lengths, shapes)
    every: dict[str, list[float]] = defaultdict(list)
    for rows in lengths.values():
        for service, length in rows:
            every[service].append(length)
    groups = [
        Group(
            service=service,
            name=name,
            per_minute=len(members) / minutes,
            shapes=[shape(trace) for trace in examples],
        )
        for (service, name), members, examples in zip(names, grouped, chosen, strict=True)
    ]
    return Profile(
        start=start,
        minutes=minutes,
        services=summary(every, minutes),
        resources=dict(sorted(resources.items())),
        spans=span_templates.items,
        logs=log_templates.items,
        groups=groups,
        sources=_sources(metrics),
    )
