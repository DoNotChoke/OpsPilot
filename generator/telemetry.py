"""Healthy telemetry for one hour, as the lines that the collector would write to Kafka.

An hour depends only on the settings, the profile and its own date. So hours can be made in any
order and side by side, and always come out the same.
"""

import json
import math
import re
from collections import defaultdict
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from functools import cached_property
from hashlib import blake2b
from random import Random
from typing import NamedTuple

from generator.config import Config, Size
from generator.profile import Group, Metric, Profile, Shape, Template

PLACE = re.compile(r"<(uuid:\d+|trace|span|time|ms|port)>")
SECOND = 1_000_000_000
HOUR = 3600 * SECOND


class Trace(NamedTuple):
    """A trace that is about to be written: an example with its own ids, start and speed."""

    shape: Shape
    id: str
    start: int
    speed: float
    spans: list[str]

    def moment(self, offset: int) -> int:
        """A time after the start, in ns since 1970."""
        return self.start + int(offset * 1000 * self.speed)

    def length(self, number: int) -> int:
        """Duration of a span in ns; the smallest measured ones were rounded to nothing."""
        return int(max(self.shape.spans[number][3], 0.5) * 1000 * self.speed)

    def uuid(self, place: str) -> str:
        """The id at a place; the same in all spans and logs of this trace."""
        text = blake2b(f"{self.id}{place}".encode(), digest_size=16).hexdigest()
        return f"{text[:8]}-{text[8:12]}-{text[12:16]}-{text[16:20]}-{text[20:]}"


def _compact(value: object) -> str:
    """JSON without spaces, as the collector writes it."""
    return json.dumps(value, separators=(",", ":"))


class _Text:
    """The fixed part of a span or log, cut at the places that are filled in later."""

    def __init__(self, template: Template) -> None:
        """Without the braces around it, because ids and times come first."""
        self.service, self.scope = template.service, _compact(template.scope)
        inner = _compact(template.fields)[1:-1]
        self.parts = PLACE.split("," + inner if inner else "")

    def fill(self, trace: Trace, number: int, moment: int) -> str:
        """The text for a span of this trace, or for a log that belongs to it."""
        if len(self.parts) == 1:
            return self.parts[0]
        filled = list(self.parts)
        for n in range(1, len(filled), 2):
            place = filled[n]
            if place == "trace":
                filled[n] = trace.id
            elif place == "span":
                filled[n] = trace.spans[number]
            elif place == "time":
                clock = datetime.fromtimestamp(moment // SECOND, UTC)
                filled[n] = f"{clock:%Y-%m-%dT%H:%M:%S}.{moment % SECOND // 1_000_000:03d}Z"
            elif place == "ms":
                filled[n] = str(trace.length(number) // 1_000_000)
            elif place == "port":
                filled[n] = str(32768 + int(trace.id[:4], 16) % 28000)
            else:
                filled[n] = trace.uuid(place)
        return "".join(filled)


class Hour:
    """Everything that is needed to write one hour."""

    def __init__(self, profile: Profile, config: Config, size: Size, day: date, hour: int) -> None:
        """Prepare the texts that all lines share."""
        self.profile, self.config, self.size = profile, config, size
        self.name = f"{config.seed}/{day.isoformat()}/{hour}"
        midnight = datetime(day.year, day.month, day.day, tzinfo=UTC)
        self.begin = int((midnight + timedelta(hours=hour)).timestamp()) * SECOND
        self.load = config.load(day, hour)
        self.resources = {name: _compact(value) for name, value in profile.resources.items()}

    @cached_property
    def traces(self) -> list[Trace]:
        """All traces that begin in this hour, in the order of their start."""
        rng = Random(f"{self.name}/traces")
        arrivals: list[tuple[int, int]] = []
        for number, group in enumerate(self.profile.groups):
            arrivals += [(moment, number) for moment in self._arrivals(group, rng)]
        found = []
        for moment, number in sorted(arrivals):
            shape = rng.choice(self.profile.groups[number].shapes)
            speed = math.exp(rng.gauss(0, self.config.jitter))
            spans = [f"{rng.getrandbits(64):016x}" for _ in shape.spans]
            found.append(Trace(shape, f"{rng.getrandbits(128):032x}", moment, speed, spans))
        return found

    def _arrivals(self, group: Group, rng: Random) -> Iterator[int]:
        """Moments at which a kind of request comes in, independent of each other."""
        per_ns = group.per_minute * self.size.scale * self.load / 60 / SECOND
        moment = rng.expovariate(per_ns)
        while moment < HOUR:
            yield self.begin + int(moment)
            moment += rng.expovariate(per_ns)

    def spans(self) -> Iterator[str]:
        """One line per trace."""
        texts = [_Text(template) for template in self.profile.spans]
        for trace in self.traces:
            by_place: dict[tuple[str, str], list[str]] = defaultdict(list)
            for n, (number, parent, offset, _) in enumerate(trace.shape.spans):
                text, own = texts[number], trace.spans[n]
                start = trace.moment(offset)
                above = f'"parentSpanId":"{trace.spans[parent]}",' if parent >= 0 else ""
                by_place[text.service, text.scope].append(
                    f'{{"traceId":"{trace.id}","spanId":"{own}",{above}"startTimeUnixNano":"{start}",'
                    f'"endTimeUnixNano":"{start + trace.length(n)}"'
                    f"{text.fill(trace, n, start)}}}"
                )
            yield self._message("resourceSpans", "scopeSpans", "spans", by_place)

    def logs(self) -> Iterator[str]:
        """One line per service and minute, in the order of time."""
        texts = [_Text(template) for template in self.profile.logs]
        batches: dict[tuple[int, str], dict[tuple[str, str], list[tuple[int, str]]]] = {}
        for trace in self.traces:
            for number, span, offset in trace.shape.logs:
                text, own = texts[number], trace.spans[span]
                moment = trace.moment(offset)
                line = (
                    f'{{"timeUnixNano":"{moment}","observedTimeUnixNano":"{moment}",'
                    f'"traceId":"{trace.id}","spanId":"{own}"{text.fill(trace, span, moment)}}}'
                )
                batch = batches.setdefault((moment // (60 * SECOND), text.service), {})
                batch.setdefault((text.service, text.scope), []).append((moment, line))
        for key in sorted(batches):
            ordered = {place: [t for _, t in sorted(rows)] for place, rows in batches[key].items()}
            yield self._message("resourceLogs", "scopeLogs", "logRecords", ordered)

    def _message(
        self, outer: str, inner: str, records: str, rows: dict[tuple[str, str], list[str]]
    ) -> str:
        """An export request with the records of several services and scopes."""
        services: dict[str, list[str]] = defaultdict(list)
        for (service, scope), lines in rows.items():
            services[service].append(f'{{"scope":{scope},"{records}":[{",".join(lines)}]}}')
        parts = [
            f'{{"resource":{self.resources[service]},"{inner}":[{",".join(scopes)}]}}'
            for service, scopes in services.items()
        ]
        return f'{{"{outer}":[{",".join(parts)}]}}'

    def metrics(self) -> Iterator[str]:
        """One line per container or deployment and interval."""
        rng = Random(f"{self.name}/metrics")
        fixed = [(_compact(s.resource), _compact(s.scope), s.metrics) for s in self.profile.sources]
        for second in range(0, 3600, self.size.metrics_seconds):
            moment = self.begin + second * SECOND
            for resource, scope, metrics in fixed:
                points = ",".join(self._point(metric, moment, rng) for metric in metrics)
                yield (
                    f'{{"resourceMetrics":[{{"resource":{resource},"scopeMetrics":'
                    f'[{{"scope":{scope},"metrics":[{points}]}}]}}]}}'
                )

    def _point(self, metric: Metric, moment: int, rng: Random) -> str:
        """One value from the measured distribution; CPU also follows the traffic."""
        value = metric.steps[0]
        if len(metric.steps) > 1:
            place = rng.random() * (len(metric.steps) - 1)
            low, high = metric.steps[int(place)], metric.steps[int(place) + 1]
            value = low + (high - low) * (place % 1)
        if metric.name == "container.cpu.usage":
            value *= self.load
        number = f'"asInt":"{round(value)}"' if metric.integer else f'"asDouble":{value:.6g}'
        return (
            f'{{"name":{_compact(metric.name)},"unit":{_compact(metric.unit)},'
            f'"gauge":{{"dataPoints":[{{"timeUnixNano":"{moment}",{number}}}]}}}}'
        )


def generate_hour(
    profile: Profile, config: Config, size: Size, day: date, hour: int
) -> dict[str, list[str]]:
    """The lines of one hour, by topic."""
    made = Hour(profile, config, size, day, hour)
    return {
        "otel.spans": list(made.spans()),
        "otel.logs": list(made.logs()),
        "otel.metrics": list(made.metrics()),
    }
