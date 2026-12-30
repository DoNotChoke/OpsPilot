"""What the jobs need from OTLP messages, and when something in them became known.

A record counts in the minute in which it was over and in Kafka, as in the features of Spark
(`live` in lakehouse/spark/features.py). What comes later than two minutes counts nowhere.
"""

import json
from collections.abc import Iterable
from typing import Any

MINUTE, LATE = 60_000, 120_000  # ms
SMOKE = "opspilot-smoke"  # what `make kafka-smoke` sends


def known(came: int, over_ns: int | None) -> int | None:
    """From when something that was over then can be used, in ms. None if it came too late."""
    if over_ns is None or came * 1000 > over_ns // 1000 + LATE * 1000:
        return None
    return max(came, over_ns // 1_000_000)


def text(value: Any) -> str | None:
    """A value of OTLP as text. Lists and objects stay JSON."""
    if not isinstance(value, dict) or not value:
        return None
    found = next(iter(value.values()))
    if found is None or isinstance(found, str):
        return found
    return json.dumps(found, ensure_ascii=False, separators=(",", ":"))


def attributes(holder: dict[str, Any]) -> dict[str, str | None]:
    """The attributes of a resource or span by name."""
    return {each["key"]: text(each.get("value")) for each in holder.get("attributes") or ()}


def nanos(*values: str | int | None) -> int | None:
    """The first time that is there."""
    return next((int(value) for value in values if value is not None), None)


def parts(message: dict[str, Any], kind: str, items: str) -> Iterable[tuple[dict[str, Any], Any]]:
    """Each span, log or metric with the attributes of its resource."""
    for part in message[f"resource{kind}"]:
        names = attributes(part.get("resource") or {})
        for scope in part.get(f"scope{kind}") or ():
            for each in scope.get(items) or ():
                yield names, each
