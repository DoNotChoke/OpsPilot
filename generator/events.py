"""The lines of `k8s.events` and `change.events`."""

import json
from bisect import bisect_left
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime
from hashlib import blake2b

from generator.incidents import SECOND, Event, Incident, Plan


def _clock(moment: int) -> str:
    """A time as Kubernetes writes it."""
    return f"{datetime.fromtimestamp(moment // SECOND, UTC):%Y-%m-%dT%H:%M:%SZ}"


def _value(value: object) -> dict[str, object]:
    """Something as OTLP writes it."""
    if isinstance(value, dict):
        items = [{"key": key, "value": _value(inner)} for key, inner in value.items()]
        return {"kvlistValue": {"values": items}}
    return {"intValue": str(value)} if isinstance(value, int) else {"stringValue": value}


def new_pod(incident: Incident) -> str:
    """Name of the pod that cannot start."""
    text = blake2b(incident.id.encode(), digest_size=5).hexdigest()
    return f"{incident.service}-{text[:5]}-{text[5:]}"


def _line(event: Event, pod: str) -> str:
    """An event as the collector passes it on; without fields that no job needs."""
    name, clock = pod if event.pod else event.service, _clock(event.moment)
    kind = "Pod" if event.pod else "Deployment"
    body = {
        "type": "ADDED",
        "object": {
            "kind": "Event",
            "apiVersion": "v1",
            "type": "Warning" if event.warning else "Normal",
            "reason": event.reason,
            "message": event.message.format(service=event.service, pod=pod),
            "involvedObject": {"kind": kind, "namespace": "shop", "name": name},
            "firstTimestamp": clock,
            "lastTimestamp": clock,
            "count": 1,
            "metadata": {
                "name": f"{name}.{event.moment:x}",
                "namespace": "shop",
                "creationTimestamp": clock,
            },
        },
    }
    resource = {"attributes": [{"key": "k8s.namespace.name", "value": {"stringValue": "shop"}}]}
    record = {"observedTimeUnixNano": str(event.moment), "body": _value(body)}
    scope = {"scope": {"name": "k8sobjectsreceiver"}, "logRecords": [record]}
    message = {"resourceLogs": [{"resource": resource, "scopeLogs": [scope]}]}
    return json.dumps(message, separators=(",", ":"))


def events(plan: Plan, pods: Mapping[str, str], begin: int, end: int) -> Iterator[str]:
    """What Kubernetes reported in this time, one line per event."""
    found = plan.events
    for event in found[bisect_left(found, begin, key=lambda event: event.moment) :]:
        if event.moment >= end:
            return
        pod, incident = pods.get(event.service, event.service), plan.at(event.moment)
        yield _line(event, new_pod(incident) if event.pod == "new" and incident else pod)


def changes(plan: Plan, begin: int, end: int) -> Iterator[str]:
    """The changes in this time, as the publisher writes them."""
    for change in plan.changes:
        if begin <= change.moment < end:
            fields = {"kind": change.kind, "target": change.target, "detail": change.detail}
            yield json.dumps({"ts": _clock(change.moment), **fields}, separators=(",", ":"))
