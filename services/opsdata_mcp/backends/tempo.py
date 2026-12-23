"""Example requests from Tempo, reduced to the path that failed or was slow."""

import asyncio
import base64
import time
from collections.abc import Mapping
from dataclasses import dataclass
from itertools import groupby
from typing import Any

from services.opsdata_mcp.backends.base import (
    BackendError,
    Exemplar,
    Hop,
    HttpSource,
    TraceExemplars,
    iso,
    span_of,
)

SEARCH = 100  # traces per search
PARALLEL = 2  # Tempo needs about 50 MB to read one trace
AROUND = 60  # seconds before and after a span in which the rest of its trace is read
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


def parse_trace(answer: Any) -> dict[str, Span]:
    """Spans of a trace by id, without the streams to flagd."""

    def hex_id(value: str) -> str:
        """Ids are base64 here, but hexadecimal in a search result."""
        return base64.b64decode(value).hex()

    spans = {}
    for resource in answer["trace"].get("resourceSpans", []):
        attributes = {a["key"]: a["value"] for a in resource["resource"]["attributes"]}
        service = attributes.get("service.name", {}).get("stringValue", "unknown")
        for scope in resource["scopeSpans"]:
            for raw in scope["spans"]:
                if raw["name"].endswith(STREAM):
                    continue
                start, status = int(raw["startTimeUnixNano"]), raw.get("status", {})
                span = Span(
                    id=hex_id(raw["spanId"]),
                    parent=hex_id(raw.get("parentSpanId", "")),
                    service=service,
                    name=raw["name"],
                    kind=raw.get("kind", "").removeprefix("SPAN_KIND_"),
                    start=start,
                    ms=(int(raw["endTimeUnixNano"]) - start) / 1e6,
                    error=status.get("code") == "STATUS_CODE_ERROR",
                    message=status.get("message", ""),
                )
                spans[span.id] = span
    return spans


def next_call(span: Span, spans: Mapping[str, Span]) -> Span | None:
    """Where to look below a span: at what failed, else at what took most of its time."""
    children = [child for child in spans.values() if child.parent == span.id]
    failed = [child for child in children if child.error]
    longest = max(failed or children, key=lambda child: child.ms, default=None)
    if longest is None or failed or span.kind == "CLIENT":  # a call leads to its receiver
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
        served = [span.name for span in part if span.kind == "SERVER"]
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


def anchors(answer: Any) -> list[tuple[str, str, int, int]]:
    """Per trace its id and its longest matching span: span id, duration and start."""
    found = []
    for item in answer.get("traces", []):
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

    async def _exemplar(self, trace_id: str, span_id: str, start: int) -> Exemplar | None:
        """Read and describe one trace; it may be gone or incomplete."""
        try:
            second = start // 10**9
            around = {"start": second - AROUND, "end": second + AROUND}
            answer = await self._http.get(f"/api/v2/traces/{trace_id}", around)
        except BackendError:
            return None
        return exemplar(trace_id, parse_trace(answer), span_id)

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
        answer = await self._http.get(
            "/api/search", {"q": query, "start": start, "end": end, "limit": SEARCH, "spss": 10}
        )
        key = 3 if only_errors else 2
        chosen = sorted(anchors(answer), key=lambda anchor: anchor[key], reverse=True)[:limit]
        traces = await asyncio.gather(*(self._exemplar(one[0], one[1], one[3]) for one in chosen))
        return TraceExemplars(service=service, window=window, traces=[t for t in traces if t])
