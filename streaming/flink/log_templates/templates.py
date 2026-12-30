"""Which template each log message has. Plain Python, so that it can be tested without Flink."""

import hashlib
import json
from typing import Any, NamedTuple

from services.common.contracts import problem
from services.common.templates import template_id
from streaming.flink.otlp import MINUTE, SMOKE, known, nanos, parts, text

TOPIC = "otel.logs"
YOUNG = 24 * 60 * MINUTE  # so long after its first log everything of a service is new


class Log(NamedTuple):
    """A log message."""

    service: str
    template_id: str
    message: str  # without the JSON around it that some services write
    id: str  # copies have the same
    known_ms: int


def said(body: Any) -> str | None:
    """The message in the body of a log, as in `stg_logs`."""
    found = text(body)
    if found and found.startswith("{"):
        try:
            inside = json.loads(found).get("message")
        except ValueError:
            return found
        if inside is not None:
            return text({"": inside})
    return found


def read(topic: str, message: str, came: int) -> tuple[list[Log], str | None]:
    """The logs of a message, and why it has to go to the dead letters, if it has to."""
    if found := problem(topic, message):
        return [], found
    copy, logs = hashlib.sha256(message.encode()).hexdigest()[:16], []
    for number, (names, log) in enumerate(parts(json.loads(message), "Logs", "logRecords")):
        service, words = names.get("service.name"), said(log.get("body"))
        at = known(came, nanos(log.get("timeUnixNano"), log.get("observedTimeUnixNano")))
        if service and service != SMOKE and words is not None and at is not None:
            logs.append(Log(service, template_id(words), words, f"{copy}/{number}", at))
    return logs, None


def is_new(first: bool, minute: int, since: int) -> int | None:
    """1 for the first time of a template. None on the first day, when everything is new."""
    return int(first) if since <= minute + MINUTE - YOUNG else None
