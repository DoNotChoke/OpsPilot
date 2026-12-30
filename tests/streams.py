"""Messages for the jobs of Flink, as the collector and `change-publisher` write them."""

import json
from datetime import UTC, datetime
from typing import Any

NOON = 1_798_200_000_000  # a full minute, in ms
MINUTE = 60_000
SERVER, CLIENT = 2, 3
Came = tuple[str, str, int]  # topic, message, and the time at which Kafka got it


def _otlp(kind: str, items: str, names: dict[str, str], *each: dict[str, Any]) -> str:
    """A message about one resource."""
    listed = [{"key": key, "value": {"stringValue": name}} for key, name in names.items()]
    part = {"resource": {"attributes": listed}, f"scope{kind}": [{"scope": {}, items: list(each)}]}
    return json.dumps({f"resource{kind}": [part]})


def nanos(ms: int) -> str:
    """A time as in OTLP."""
    return str(ms * 1_000_000)


def request(
    service: str,
    at: int,
    number: int = 0,
    *,
    failed: bool = False,
    asks: str = "",
    how: str = "server.address",
    name: str = "charge",
    late: int = 0,
) -> Came:
    """A span of 10 ms that ends at a time: an answer, or a call of another service."""
    span = {
        "traceId": f"{at:020x}{number:012x}",
        "spanId": f"{number:016x}",
        "name": name,
        "kind": CLIENT if asks else SERVER,
        "startTimeUnixNano": nanos(at - 10),
        "endTimeUnixNano": nanos(at),
        "status": {"code": 2} if failed else {},
        "attributes": [{"key": how, "value": {"stringValue": asks}}] if asks else [],
    }
    return "otel.spans", _otlp("Spans", "spans", {"service.name": service}, span), at + late


def pods(service: str, at: int, desired: int, available: int) -> Came:
    """How many pods a Deployment should have and has."""
    metrics = [
        {
            "name": f"k8s.deployment.{name}",
            "unit": "{pod}",
            "gauge": {"dataPoints": [{"timeUnixNano": nanos(at), "asInt": str(value)}]},
        }
        for name, value in (("desired", desired), ("available", available))
    ]
    names = {"k8s.namespace.name": "shop", "k8s.deployment.name": service}
    return "otel.metrics", _otlp("Metrics", "metrics", names, *metrics), at


def ready(pod: str, at: int, value: int) -> Came:
    """Whether the container of a pod is ready."""
    point = {"timeUnixNano": nanos(at), "asInt": str(value)}
    metric = {"name": "k8s.container.ready", "gauge": {"dataPoints": [point]}}
    names = {"k8s.namespace.name": "shop", "k8s.pod.name": pod}
    return "otel.metrics", _otlp("Metrics", "metrics", names, metric), at


def change(service: str, at: int, kind: str = "deploy") -> Came:
    """A change, published three seconds later."""
    moment = datetime.fromtimestamp(at / 1000, UTC)
    ts = f"{moment:%Y-%m-%dT%H:%M:%S}.{at % 1000:03d}Z"
    text = json.dumps({"ts": ts, "kind": kind, "target": service, "detail": "image 1 -> 2"})
    return "change.events", text, at + 3000


def log(service: str, at: int, body: str, late: int = 0) -> Came:
    """A log message."""
    record = {"timeUnixNano": nanos(at), "body": {"stringValue": body}, "severityNumber": 9}
    return "otel.logs", _otlp("Logs", "logRecords", {"service.name": service}, record), at + late
