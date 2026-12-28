"""Telemetry for one hour, as the lines that the collector would write to Kafka.

An hour depends only on the settings, the profile and its own date. So hours can be made in any
order and side by side, and always come out the same.
"""

import json
import math
import re
from bisect import bisect_left
from collections import Counter, defaultdict
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from functools import cached_property
from hashlib import blake2b
from random import Random
from typing import NamedTuple

from generator import defects
from generator.config import Config, Size
from generator.events import changes, events, new_pod
from generator.incidents import QUEUE, Incident, plan
from generator.profile import Group, Metric, Profile, Shape, Template, attribute
from generator.traces import Blow, Story, retell

PLACE = re.compile(r"<(uuid:\d+|trace|span|time|ms|port)>")
SECOND = 1_000_000_000
HOUR = 3600 * SECOND
CORE = 1.0  # CPU limit of the services that have one, and what a busy one uses
BAD = {"200": "500", "0": "13", "OK": "INTERNAL"}  # status codes of a failed call


class Trace(NamedTuple):
    """A trace that is about to be written: an example with its own ids, start and speed."""

    story: Story
    id: str
    start: int
    speed: float
    spans: list[str]
    user: frozenset[str] = frozenset()  # places of the id of the user, if it is the hot one
    hot: str = ""

    def moment(self, offset: int) -> int:
        """A time after the start, in ns since 1970."""
        return self.start + int(offset * 1000 * self.speed)

    def length(self, number: int) -> int:
        """Duration of a span in ns; the smallest measured ones were rounded to nothing."""
        return int(max(self.story.spans[number][3], 0.5) * 1000 * self.speed)

    def uuid(self, place: str) -> str:
        """The id at a place; the same in all spans and logs of this trace."""
        if place in self.user:
            return self.hot
        text = blake2b(f"{self.id}{place}".encode(), digest_size=16).hexdigest()
        return f"{text[:8]}-{text[8:12]}-{text[12:16]}-{text[16:20]}-{text[20:]}"


class Made(NamedTuple):
    """One hour: lines by topic, spans that arrive in the next hour, and how many defects."""

    lines: dict[str, list[str]]
    late: list[str]
    defects: Counter[str]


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
        self.is_json = False  # a log in the new format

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


def _failed(template: Template, error: str) -> Template:
    """The same span with an error: its status and the codes among its attributes."""
    fields = {**template.fields, "status": {"code": 2, "message": error}}
    changed = []
    for item in fields.get("attributes", []):
        [(kind, value)] = item["value"].items() if "status_code" in item["key"] else [("", "")]
        changed.append({**item, "value": {kind: BAD[value]}} if value in BAD else item)
    if changed:
        fields["attributes"] = changed
    return template.model_copy(update={"fields": fields})


class Hour:
    """Everything that is needed to write one hour."""

    def __init__(self, profile: Profile, config: Config, size: Size, day: date, hour: int) -> None:
        """Prepare the texts that all lines share."""
        self.profile, self.config, self.size = profile, config, size
        self.name = f"{config.seed}/{day.isoformat()}/{hour}"
        midnight = datetime(day.year, day.month, day.day, tzinfo=UTC)
        self.begin = int((midnight + timedelta(hours=hour)).timestamp()) * SECOND
        self.load = config.load(day, hour)
        self.plan, self.new_logs = plan(config), defects.expected_json(config, day)
        self.skew = defects.skew(config, list(profile.services), day, hour)
        self.done = Counter({"hours": 1, "skewed_hours": len(self.skew)})
        self.slower: dict[str, float] = {}
        self.versions: dict[str, str] = {}
        if (release := config.release) and day >= release.day:
            self.slower[release.service] = release.slower
            self.versions[release.service] = release.version
        self.resources = {name: _compact(self._resource(name)) for name in profile.resources}
        self.pods, self.limits = dict[str, str](), dict[str, float]()
        for source in profile.sources:
            if name := attribute(source.resource, "k8s.container.name"):
                self.pods[name] = attribute(source.resource, "k8s.pod.name") or name
                for metric in source.metrics:
                    if metric.name == "k8s.container.memory_limit":
                        self.limits[name] = metric.steps[0]
        self.log_scopes = {t.service: t.scope for t in reversed(profile.logs)}
        self._span_texts: dict[tuple[int, str], _Text] = {}
        self._log_texts: dict[tuple[str, str, str], _Text] = {}

    def _resource(self, service: str) -> dict[str, object]:
        """What a service tells about itself, with the version it has now."""
        resource = self.profile.resources[service]
        if service not in self.versions:
            return resource
        version = {"key": "service.version", "value": {"stringValue": self.versions[service]}}
        rest = [item for item in resource["attributes"] if item["key"] != "service.version"]
        return {"attributes": [*rest, version]}

    @cached_property
    def _users(self) -> list[frozenset[str]]:
        """Per span template, the places that hold the id of the user."""
        found = []
        for template in self.profile.spans:
            values = [
                item["value"].get("stringValue", "")
                for item in template.fields.get("attributes", [])
                if item["key"] in defects.USERS
            ]
            found.append(frozenset(v[1:-1] for v in values if v.startswith("<uuid:")))
        return found

    def _story(self, shape: Shape, start: int, speed: float, rng: Random) -> Story:
        """The example trace as it goes at this moment: with an incident, or a call that fails."""
        incident, stray = self.plan.at(start), rng.random() < self.config.incidents.stray_errors
        if not (incident or stray or self.slower):
            return Story(shape.spans, shape.logs)
        lucky = rng.randrange(1, 9)

        def judge(caller: str, service: str, offset: float) -> Blow | None:
            """What the incident does to a call; without one the n-th call can fail."""
            nonlocal lucky
            lucky -= 1
            if stray and lucky == 0:
                return Blow(error="unavailable: connection reset by peer")
            moment = start + int(offset * 1000 * speed)
            return incident.blow(caller, service, moment, rng) if incident else None

        return retell(shape, self.profile.spans, judge, self.slower)

    @cached_property
    def traces(self) -> list[Trace]:
        """All traces that begin in this hour, in the order of their start."""
        rng = Random(f"{self.name}/traces")
        arrivals: list[tuple[int, int]] = []
        for number, group in enumerate(self.profile.groups):
            arrivals += [(moment, number) for moment in self._arrivals(group, rng)]
        found, trouble = [], Random(f"{self.name}/trouble")
        popular = Random(f"{self.name}/users")
        hot, share = defects.hot_user(self.config.seed), self.config.defects.hot_user
        for moment, number in sorted(arrivals):
            shape = rng.choice(self.profile.groups[number].shapes)
            speed = math.exp(rng.gauss(0, self.config.jitter))
            spans = [f"{rng.getrandbits(64):016x}" for _ in shape.spans]
            story = self._story(shape, moment, speed, trouble)
            user = frozenset[str]().union(*(self._users[row[0]] for row in shape.spans))
            is_hot = bool(user) and popular.random() < share
            # a request that failed early may never have reached a span with the user in it
            seen = any(self._users[row[0]] for row in story.spans)
            self.done.update(user_requests=seen, hot_requests=seen and is_hot)
            name = f"{rng.getrandbits(128):032x}"
            found.append(
                Trace(story, name, moment, speed, spans, user if is_hot else frozenset(), hot)
            )
        return found

    def _arrivals(self, group: Group, rng: Random) -> Iterator[int]:
        """Moments at which a kind of request comes in, independent of each other."""
        per_ns = group.per_minute * self.size.scale * self.load / 60 / SECOND
        moment = rng.expovariate(per_ns)
        while moment < HOUR:
            yield self.begin + int(moment)
            moment += rng.expovariate(per_ns)

    def _span(self, trace: Trace, n: int) -> tuple[tuple[str, str], str]:
        """Where a span belongs, and its text."""
        number, parent, offset, _ = trace.story.spans[n]
        key = number, trace.story.failed.get(n, "")
        if (text := self._span_texts.get(key)) is None:
            template = self.profile.spans[number]
            text = _Text(_failed(template, key[1]) if key[1] else template)
            self._span_texts[key] = text
        start = trace.moment(offset) + self.skew.get(text.service, 0)
        above = f'"parentSpanId":"{trace.spans[parent]}",' if parent >= 0 else ""
        return (text.service, text.scope), (
            f'{{"traceId":"{trace.id}","spanId":"{trace.spans[n]}",{above}'
            f'"startTimeUnixNano":"{start}","endTimeUnixNano":"{start + trace.length(n)}"'
            f"{text.fill(trace, n, start)}}}"
        )

    def spans(self) -> tuple[list[str], list[str]]:
        """One line per trace, and one per span that comes late or twice; in the order in which
        they arrive. The second list arrives in the next hour."""
        rng = Random(f"{self.name}/defects")
        found: list[tuple[int, str]] = []
        for trace in self.traces:
            by_place: dict[tuple[str, str], list[str]] = defaultdict(list)
            for n, row in enumerate(trace.story.spans):
                fate = defects.fate(self.config.defects, rng)
                place, text = self._span(trace, n)
                if not fate.late:
                    by_place[place].append(text)
                for delay in filter(None, fate):
                    arrival = min(trace.moment(row[2]) + delay, self.begin + 2 * HOUR - 1)
                    line = self._message("resourceSpans", "scopeSpans", "spans", {place: [text]})
                    found.append((arrival, line))
                self.done.update(late_spans=bool(fate.late), duplicate_spans=bool(fate.copy))
            self.done["spans"] += len(trace.story.spans)
            if by_place:
                line = self._message("resourceSpans", "scopeSpans", "spans", by_place)
                found.append((trace.start, line))
        found.sort(key=lambda row: row[0])
        cut = bisect_left(found, self.begin + HOUR, key=lambda row: row[0])
        return [line for _, line in found[:cut]], [line for _, line in found[cut:]]

    def _log_text(self, template: Template) -> _Text:
        """The text of a log in the format of this day."""
        text = _Text(changed := defects.as_json(template) if self.new_logs else template)
        text.is_json = changed is not template
        return text

    def _own_text(self, service: str, level: str, message: str) -> _Text:
        """A log that the shop did not write while it was measured."""
        key = service, level, message
        if key not in self._log_texts:
            number = {"severityNumber": 17 if level == "ERROR" else 9, "severityText": level}
            fields = {**number, "body": {"stringValue": message}}
            template = Template(service=service, scope=self.log_scopes[service], fields=fields)
            self._log_texts[key] = self._log_text(template)
        return self._log_texts[key]

    def _records(self) -> Iterator[tuple[int, _Text, str]]:
        """Time, kind and text of every log."""
        texts = [self._log_text(template) for template in self.profile.logs]
        for trace in self.traces:
            story = trace.story
            rows = [(texts[number], span, offset) for number, span, offset in story.logs]
            rows += [
                (self._own_text(service, "ERROR", text), span, offset)
                for service, text, span, offset in story.cries
                if service in self.log_scopes
            ]
            for text, span, offset in rows:
                moment = trace.moment(offset) + self.skew.get(text.service, 0)
                filled = text.fill(trace, span, moment)
                if text.service == defects.PROXY and span in story.failed:
                    filled = filled.replace('HTTP/1.1\\" 200', 'HTTP/1.1\\" 500')
                ids = f'"traceId":"{trace.id}","spanId":"{trace.spans[span]}"'
                yield moment, text, ids + filled
        nobody = Trace(Story([(0, -1, 0, 0)], []), "", 0, 1, [""])
        for moment, service in self.plan.starts():
            if self.begin <= moment < self.begin + HOUR and service in self.log_scopes:
                text = self._own_text(service, "INFO", f"{service} started")
                yield moment, text, text.fill(nobody, 0, moment)[1:]

    def logs(self) -> Iterator[str]:
        """One line per service and minute, in the order of time."""
        batches: dict[tuple[int, str], dict[tuple[str, str], list[tuple[int, str]]]] = {}
        for moment, text, filled in self._records():
            line = f'{{"timeUnixNano":"{moment}","observedTimeUnixNano":"{moment}",{filled}}}'
            batch = batches.setdefault((moment // (60 * SECOND), text.service), {})
            batch.setdefault((text.service, text.scope), []).append((moment, line))
            if text.service != defects.PROXY:
                self.done.update(logs=1, json_logs=text.is_json)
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
        fixed = []
        for source in self.profile.sources:
            name = attribute(source.resource, "k8s.container.name")
            name = name or attribute(source.resource, "k8s.deployment.name") or ""
            fixed.append((name, _compact(source.resource), _compact(source.scope), source.metrics))
        for second in range(0, 3600, self.size.metrics_seconds):
            moment = self.begin + second * SECOND
            incident = self.plan.at(moment)
            for name, resource, scope, metrics in fixed:
                points = ",".join(self._point(name, m, moment, incident, rng) for m in metrics)
                yield _metric_line(resource, scope, points)
                if incident and incident.service == name and "missing_image" in incident.params:
                    yield from self._waiting(incident, resource, scope, metrics, moment)
            if QUEUE[0] in self.profile.services:
                yield self._lag(moment, incident, rng)

    def _waiting(
        self, incident: Incident, resource: str, scope: str, metrics: list[Metric], moment: int
    ) -> Iterator[str]:
        """State of a second pod that cannot start, next to the one that still works."""
        points = [
            _gauge(metric, moment, 0)
            for metric in metrics
            if metric.name in ("k8s.container.ready", "k8s.container.restarts")
        ]
        if points:
            pod = _compact(self.pods[incident.service])
            resource = resource.replace(pod, _compact(new_pod(incident)))
            yield _metric_line(resource, scope, ",".join(points))

    def _lag(self, moment: int, incident: Incident | None, rng: Random) -> str:
        """Messages that wait for the consumer. The shop has no queue: this is our own idea."""
        waiting = rng.randrange(4)
        if incident and incident.fault_type == "kafka_lag":
            seconds = (moment - incident.start) // SECOND
            waiting += seconds * int(incident.params["messages_per_s"])
        names = {"group": QUEUE[0], "topic": QUEUE[1]}
        attributes = [{"key": key, "value": {"stringValue": name}} for key, name in names.items()]
        point = {"timeUnixNano": str(moment), "asInt": str(waiting), "attributes": attributes}
        metric = {
            "name": "kafka.consumer_group.lag",
            "unit": "{messages}",
            "gauge": {"dataPoints": [point]},
        }
        place = {"key": "k8s.namespace.name", "value": {"stringValue": "shop"}}
        return _metric_line(
            _compact({"attributes": [place]}), '{"name":"kafkametricsreceiver"}', _compact(metric)
        )

    def _point(
        self, service: str, metric: Metric, moment: int, incident: Incident | None, rng: Random
    ) -> str:
        """One value from the measured distribution; CPU also follows the traffic."""
        value = metric.steps[0]
        if len(metric.steps) > 1:
            place = rng.random() * (len(metric.steps) - 1)
            low, high = metric.steps[int(place)], metric.steps[int(place) + 1]
            value = low + (high - low) * (place % 1)
        if metric.name == "container.cpu.usage":
            value *= self.load
        if metric.name == "k8s.container.restarts":
            value += self.plan.restarts(service, moment)
        if incident and incident.service == service:
            value = self._hurt(metric.name, value, moment, incident)
        return _gauge(metric, moment, value)

    def _hurt(self, name: str, value: float, moment: int, incident: Incident) -> float:
        """A metric of the broken service."""
        down = [begin <= moment < end for begin, end in incident.outages]
        if name in ("k8s.container.ready", "k8s.deployment.available"):
            return 0 if any(down) else value
        if name == "container.cpu.usage":
            busy = incident.fault_type == "cpu_saturation"
            return CORE * (0.93 + value % 0.07) if busy else 0 if any(down) else value
        if name == "container.memory.working_set":
            full = 0.0
            if incident.fault_type == "cache_failure":
                full = (moment - incident.start) / (incident.end - incident.start)
            elif incident.fault_type == "oom":  # it fills up again after each start
                began = max((e for _, e in incident.outages if e <= moment), default=incident.start)
                full = min(1, (moment - began) / SECOND / incident.params["up_s"])
            return value + max(0, self.limits.get(incident.service, value) - value) * full * 0.98
        return value


def _metric_line(resource: str, scope: str, points: str) -> str:
    """An export request with the metrics of one source."""
    return (
        f'{{"resourceMetrics":[{{"resource":{resource},"scopeMetrics":'
        f'[{{"scope":{scope},"metrics":[{points}]}}]}}]}}'
    )


def _gauge(metric: Metric, moment: int, value: float) -> str:
    """A metric with one value."""
    number = f'"asInt":"{round(value)}"' if metric.integer else f'"asDouble":{value:.6g}'
    return (
        f'{{"name":{_compact(metric.name)},"unit":{_compact(metric.unit)},'
        f'"gauge":{{"dataPoints":[{{"timeUnixNano":"{moment}",{number}}}]}}}}'
    )


def generate_hour(profile: Profile, config: Config, size: Size, day: date, hour: int) -> Made:
    """Everything that is written about one hour."""
    made = Hour(profile, config, size, day, hour)
    spans, late = made.spans()
    lines = {
        "otel.spans": spans,
        "otel.logs": list(made.logs()),
        "otel.metrics": list(made.metrics()),
        "k8s.events": list(events(made.plan, made.pods, made.begin, made.begin + HOUR)),
        "change.events": list(changes(made.plan, made.begin, made.begin + HOUR)),
    }
    return Made(lines, late, made.done)
