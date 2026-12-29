"""Dirty data at known rates: what is made, and how much of it is found again in the files."""

import json
from collections import Counter
from collections.abc import Iterable, Iterator, Sequence
from datetime import date
from hashlib import blake2b
from math import floor
from random import Random
from typing import Any, NamedTuple

from generator.config import Config, Defects
from generator.profile import Message, Template, attribute

SECOND = 1_000_000_000
LATE = 60 * SECOND  # behind the newest span so far; a trace normally takes a few seconds
USERS = ("user.id", "session.id")  # attributes with the id of the user
PROXY = "frontend-proxy"  # not our program, so its access log keeps its format


class Fate(NamedTuple):
    """When a span arrives, in ns after it was made, and when its copy does. 0: with its trace."""

    late: int = 0
    copy: int = 0


NORMAL = Fate()


def fate(defects: Defects, rng: Random) -> Fate:
    """What happens to one span on its way."""
    late = copy = 0
    if rng.random() < defects.late_spans:
        late = int(rng.uniform(*defects.late_minutes) * 60 * SECOND)
    if rng.random() < defects.duplicate_spans:
        copy = late + int(rng.uniform(1, 30) * SECOND)  # a sender tries again
    return Fate(late, copy) if late or copy else NORMAL


def hot_user(seed: int) -> str:
    """Id of the user who sends so many requests, the same in all days."""
    text = blake2b(f"{seed}/hot user".encode(), digest_size=16).hexdigest()
    return f"{text[:8]}-{text[8:12]}-{text[12:16]}-{text[16:20]}-{text[20:]}"


def skew(config: Config, services: Sequence[str], day: date, hour: int) -> dict[str, int]:
    """The service whose clock is wrong in this hour, and by how many ns. Mostly none."""
    rate, rng = config.defects.skewed_hours, Random(f"{config.seed}/{day.isoformat()}/{hour}/skew")
    number = (day - config.first_day).days * 24 + hour
    phase = Random(f"{config.seed}/skew").random()
    # counted instead of drawn: such hours are few, and chance would move their share too much
    if floor((number + 1) * rate + phase) == floor(number * rate + phase):
        return {}
    size = int(rng.uniform(*config.defects.skew_seconds) * SECOND)
    return {rng.choice(sorted(services)): rng.choice((-size, size))}


def as_json(template: Template) -> Template:
    """The same log after the change of format: level and logger are now part of the text."""
    fields = dict(template.fields)
    if template.service == PROXY or "stringValue" not in fields.get("body", {}):
        return template
    level = fields.pop("severityText", "INFO")
    fields.pop("severityNumber", None)
    entry = {"time": "<time>", "level": level, "message": fields["body"]["stringValue"]}
    if logger := template.scope.get("name"):
        entry["logger"] = logger
    fields["body"] = {"stringValue": json.dumps(entry, separators=(",", ":"))}
    return template.model_copy(update={"fields": fields})


def _spans(message: Message) -> Iterator[tuple[str, dict[str, Any]]]:
    """Service and fields of the spans of a message."""
    for part in message["resourceSpans"]:
        service = attribute(part["resource"], "service.name") or ""
        for scope in part["scopeSpans"]:
            for span in scope["spans"]:
                yield service, span


def once(messages: Iterable[Message]) -> Iterator[Message]:
    """The messages without the spans that were there before."""
    seen: set[str] = set()
    for message in messages:
        ids = {span["spanId"] for _, span in _spans(message)}
        if not ids & seen:
            yield message
        seen |= ids  # only messages with a single span come twice


def _is_json(text: str) -> bool:
    """Whether a log is in the new format."""
    if not text.startswith("{"):
        return False
    try:
        return "message" in json.loads(text)
    except ValueError:
        return False


def measure(
    spans: Iterable[Message], late: Iterable[Message], logs: Iterable[Message]
) -> Counter[str]:
    """Count the defects of one hour as a reader sees them, without knowing how they were made.

    `spans` came in this hour and `late` in the next one.
    """
    found: Counter[str] = Counter(hours=1)
    seen: dict[str, tuple[str, dict[str, Any]]] = {}
    newest = 0
    for next_hour, messages in ((False, spans), (True, late)):
        for message in messages:
            rows = list(_spans(message))
            start = min(int(span["startTimeUnixNano"]) for _, span in rows)
            newest = max(newest, start)
            for service, span in rows:
                if span["spanId"] in seen:
                    found["duplicate_spans"] += 1
                    continue
                seen[span["spanId"]] = service, span
                found["spans"] += 1
                found["late_spans"] += next_hour or newest - start > LATE
    users: dict[str, str] = {}
    for _, span in seen.values():
        for item in span.get("attributes", []):
            if item["key"] in USERS and (user := item["value"]["stringValue"]):  # can be empty
                users.setdefault(span["traceId"], user)
    found["user_requests"] = len(users)
    found["hot_requests"] = max(Counter(users.values()).values(), default=0)
    found["skewed_hours"] = bool(wrong_clocks(seen))
    for message in logs:
        for part in message["resourceLogs"]:
            if attribute(part["resource"], "service.name") == PROXY:
                continue
            for scope in part["scopeLogs"]:
                for record in scope["logRecords"]:
                    found["logs"] += 1
                    found["json_logs"] += _is_json(record["body"].get("stringValue", ""))
    return found


def wrong_clocks(spans: dict[str, tuple[str, dict[str, Any]]]) -> set[str]:
    """Services whose calls almost never lie inside the call of the other side.

    A clock that is wrong makes all calls from and to its service look impossible.
    """
    every, odd = Counter[str](), Counter[str]()
    for service, span in spans.values():
        caller, parent = spans.get(span.get("parentSpanId", ""), (service, span))
        if caller == service:
            continue
        begin, first, last = (
            int(value)
            for value in (
                span["startTimeUnixNano"],
                parent["startTimeUnixNano"],
                parent["endTimeUnixNano"],
            )
        )
        wrong = not first - SECOND // 5 <= begin <= last + SECOND // 5
        for name in (caller, service):
            every[name] += 1
            odd[name] += wrong
    return {name for name, count in every.items() if odd[name] > 0.8 * count}


def expected_json(config: Config, day: date) -> bool:
    """Whether the services write JSON on this day."""
    since = config.defects.json_logs_from
    return since is not None and day >= since


def report(config: Config, days: Sequence[date], made: Counter[str], found: Counter[str]) -> str:
    """Rates as configured, as counted while making, and as found in the files."""
    defects = config.defects
    new = sum(expected_json(config, day) for day in days) / len(days)
    rows = [f"{'':30}{'configured':>11}{'made':>11}{'found':>11}{'count':>12}"]
    for name, rate, part, whole in (
        ("spans sent twice", defects.duplicate_spans, "duplicate_spans", "spans"),
        ("late spans", defects.late_spans, "late_spans", "spans"),
        ("requests of the hottest user", defects.hot_user, "hot_requests", "user_requests"),
        ("hours with a wrong clock", defects.skewed_hours, "skewed_hours", "hours"),
        ("logs in JSON", new, "json_logs", "logs"),
    ):
        shares = [counts[part] / max(1, counts[whole]) for counts in (made, found)]
        # chance alone moves a rate that rests on a few cases
        enough = rate * found[whole] >= 100
        off = any(abs(share - rate) > 0.1 * rate for share in shares) and enough
        same = made[part] == found[part]
        rows.append(
            f"{name:30}{rate:11.4f}{shares[0]:11.4f}{shares[1]:11.4f}{found[part]:>12}"
            f"{' !' if off or not same else ''}"
        )
    return "\n".join(rows)
