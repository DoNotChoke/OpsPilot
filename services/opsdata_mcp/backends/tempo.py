"""Example requests from Tempo, reduced to the path that failed or was slow."""

import time
from collections.abc import Mapping
from dataclasses import dataclass
from itertools import groupby
from typing import Any

from services.common.http import HttpSource
from services.opsdata_mcp.backends.base import (
    Exemplar,
    Hop,
    TraceExemplars,
    iso,
    span_of,
)

SEARCH = 100  # traces per search
SPANS = 500  # per trace; Tempo allows this many in observability/values/tempo.yaml
FIELDS = "name, kind, status, statusMessage, span:parentID, resource.service.name"
AROUND = 60  # seconds before the window in which its requests may have begun
PARALLEL = 4  # queries at a time, to protect Tempo's memory
MESSAGE = 300
STREAM = "EventStream"  # each service keeps one open to flagd; it always ends with an error
CLIENT = "load-generator"  # its traces hold many requests; it is not part of the shop


@dataclass(frozen=True)
class Span:
    """The parts of a span that matter here."""

    id: str
    parent: str
    service: str
    name: str
    kind: str
    start: int
    ms: float
    error: bool
    message: str


def parse_spans(trace: Any) -> dict[str, Span]:
    """Spans by id, from one trace of a search that selected `FIELDS`."""
    spans = {}
    for raw in trace["spanSet"]["spans"]:
        if raw.get("name", "").endswith(STREAM):
            continue
        values = {a["key"]: a["value"].get("stringValue", "") for a in raw.get("attributes", [])}
        span = Span(
            id=raw["spanID"].zfill(16),
            parent=values.get("span:parentID", "").zfill(16),
            service=values.get("service.name", "unknown"),
            name=raw.get("name") or "unnamed",
            kind=values.get("kind", ""),
            start=int(raw["startTimeUnixNano"]),
            ms=int(raw.get("durationNanos", 0)) / 1e6,
            error=values.get("status") == "error",
            message=values.get("statusMessage", ""),
        )
        spans[span.id] = span
    return spans


def next_call(span: Span, spans: Mapping[str, Span]) -> Span | None:
    """Where to look below a span: at what failed, else at what took most of its time."""
    children = [child for child in spans.values() if child.parent == span.id]
    failed = [child for child in children if child.error]
    longest = max(failed or children, key=lambda child: child.ms, default=None)
    if longest is None or failed or span.kind == "client":  # a call leads to its receiver
        return longest
    return longest if longest.ms >= span.ms / 2 else None


def chain(anchor: Span, spans: Mapping[str, Span]) -> list[Span]:
    """From the entry of the request, through the anchor, to the deepest relevant span."""
    path, seen = [anchor], {anchor.id}
    while (parent := spans.get(path[0].parent)) and parent.id not in seen:
        path.insert(0, parent)
        seen.add(parent.id)
    while (child := next_call(path[-1], spans)) and child.id not in seen:
        path.append(child)
        seen.add(child.id)
    return [span for span in path if span.service != CLIENT] or path


def exemplar(trace_id: str, spans: Mapping[str, Span], anchor_id: str) -> Exemplar | None:
    """Describe a trace; None while the anchor span has not arrived."""
    anchor = spans.get(anchor_id.zfill(16))
    if anchor is None:
        return None
    path = chain(anchor, spans)
    hops, waited = [], None
    for service, group in groupby(path, key=lambda span: span.service):
        part = list(group)
        served = [span.name for span in part if span.kind == "server"]
        hops.append(
            Hop(
                service=service,
                operation=(served or [part[0].name])[-1],
                duration_ms=round(part[0].ms, 1),
                waited_ms=waited,
                error=any(span.error for span in part),
            )
        )
        waited = round(part[-1].ms, 1)
    failed = [span for span in reversed(path) if span.error]
    told = next((span for span in failed if span.message), failed[0] if failed else None)
    return Exemplar(
        trace_id=trace_id.zfill(32),
        ts=iso(path[0].start),
        root_span=f"{hops[0].service} {hops[0].operation}",
        duration_ms=round(path[0].ms, 1),
        error=f"{told.service} {told.name}: {told.message or 'failed'}"[:MESSAGE] if told else None,
        path=hops,
    )


def anchors(traces: Any) -> list[tuple[str, str, int, int]]:
    """Per trace its id and its longest matching span: span id, duration and start."""
    found = []
    for item in traces:
        span = max(item["spanSet"]["spans"], key=lambda s: int(s.get("durationNanos", 0)))
        found.append(
            (
                item["traceID"],
                span["spanID"],
                int(span.get("durationNanos", 0)),
                int(span["startTimeUnixNano"]),
            )
        )
    return found


class TempoTraces:
    """TraceBackend on Tempo."""

    def __init__(self, url: str) -> None:
        """Connect to one Tempo."""
        self._http = HttpSource("Tempo", url, parallel=PARALLEL)

    async def _search(self, query: str, start: int, end: int, limit: int, spans: int) -> Any:
        """Traces with their matching spans."""
        params: dict[str, str | int] = {
            "q": query,
            "start": start,
            "end": end,
            "limit": limit,
            "spss": spans,
        }
        return (await self._http.get("/api/search", params)).get("traces", [])

    async def _spans(self, trace_ids: list[str], start: int, end: int) -> dict[str, Any]:
        """All spans of some traces. Reading whole traces by id takes ten times the memory."""
        ids = " || ".join(f'trace:id="{trace_id.zfill(32)}"' for trace_id in trace_ids)
        query = f'{{({ids}) && resource.service.name != "flagd"}} | select({FIELDS})'
        found = await self._search(query, start, end, len(trace_ids), SPANS)
        return {trace["traceID"]: parse_spans(trace) for trace in found}

    async def get_trace_exemplars(
        self, service: str, window: str, only_errors: bool, limit: int
    ) -> TraceExemplars:
        """The newest failed requests, or the ones whose callers waited longest."""
        own = f'resource.service.name="{service}"'
        if only_errors:
            query = f'{{{own} && status=error && name !~ ".*{STREAM}"}}'
        else:
            query = f"{{{own} && kind=server}} < {{kind=client}}"
        end = int(time.time())
        start = end - int(span_of(window).total_seconds())
        found = anchors(await self._search(query, start, end, SEARCH, 10))
        key = 3 if only_errors else 2
        chosen = sorted(found, key=lambda anchor: anchor[key], reverse=True)[:limit]
        if not chosen:
            return TraceExemplars(service=service, window=window, traces=[])
        spans = await self._spans([anchor[0] for anchor in chosen], start - AROUND, end)
        traces = [exemplar(one[0], spans.get(one[0], {}), one[1]) for one in chosen]
        return TraceExemplars(service=service, window=window, traces=[t for t in traces if t])
