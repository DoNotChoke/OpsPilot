"""Log search in Loki, grouped by template."""

import asyncio
import hashlib
import json
import re
import time
from collections.abc import Iterable
from typing import NamedTuple

from services.common.http import HttpSource
from services.opsdata_mcp.backends.base import LogGroup, LogSearch, iso, span_of

SERIOUS = "critical|error|fatal|warn"
READ = 500  # lines per query
MESSAGE = 300
ORDER = ("fatal", "critical", "error", "warn")


class Line(NamedTuple):
    """One log line."""

    nanoseconds: int
    level: str
    message: str


def quoted(text: str) -> str:
    """A LogQL string that is a pattern for exactly this text, in any case."""
    clean = text.encode("utf-8", "replace").decode()
    return json.dumps("(?i)" + re.escape(clean), ensure_ascii=False)


def logql(service: str, query: str | None, serious: bool) -> str:
    """Lines of a service that contain `query`: either errors and warnings, or the others."""
    text = f" |~ {quoted(query)}" if query else ""
    levels = f'| detected_level{"=~" if serious else "!~"}"{SERIOUS}"'
    return f'{{service_name="{service}"}}{text} {levels} | keep detected_level'


def template_id(message: str) -> str:
    """Same for messages that differ only in words with a digit."""
    template = re.sub(r"\S*\d\S*(\s+\S*\d\S*)*", "<*>", message)
    return hashlib.sha256(template.encode()).hexdigest()[:8]


def group(lines: Iterable[Line], limit: int) -> list[LogGroup]:
    """One entry per level and template: errors first, then the newest."""
    groups: dict[tuple[str, str], tuple[Line, int]] = {}
    for line in lines:
        key = (line.level, template_id(line.message))
        newest, count = groups.get(key, (line, 0))
        groups[key] = (max(newest, line), count + 1)

    def rank(item: tuple[tuple[str, str], tuple[Line, int]]) -> tuple[int, int]:
        """Severity, then age."""
        (level, _), (newest, _) = item
        severity = ORDER.index(level) if level in ORDER else len(ORDER)
        return severity, -newest.nanoseconds

    return [
        LogGroup(
            ts=iso(newest.nanoseconds),
            level=level,
            template_id=template,
            count=count,
            message=" ".join(newest.message.split())[:MESSAGE],
        )
        for (level, template), (newest, count) in sorted(groups.items(), key=rank)[:limit]
    ]


class LokiLogs:
    """LogBackend on Loki."""

    def __init__(self, url: str) -> None:
        """Connect to one Loki."""
        self._http = HttpSource("Loki", url)

    async def _lines(self, query: str, start: int, end: int) -> list[Line]:
        """The newest lines of a query."""
        answer = await self._http.get(
            "/loki/api/v1/query_range",
            {"query": query, "start": start, "end": end, "limit": READ, "direction": "backward"},
        )
        return [
            Line(int(entry[0]), stream["stream"].get("detected_level", "unknown"), entry[1])
            for stream in answer["data"]["result"]
            for entry in stream["values"]
        ]

    async def search_logs(
        self, service: str, query: str | None, window: str, limit: int
    ) -> LogSearch:
        """Errors are read separately, so that ordinary lines cannot crowd them out."""
        end = time.time_ns()
        start = end - int(span_of(window).total_seconds()) * 10**9
        queries = [logql(service, query, serious) for serious in (True, False)]
        found = await asyncio.gather(*(self._lines(text, start, end) for text in queries))
        lines = [line for part in found for line in part]
        return LogSearch(
            service=service, window=window, scanned=len(lines), logs=group(lines, limit)
        )
