"""Which alerts are one incident. Pure functions: the order in which alerts come does not matter."""

import hashlib
from collections.abc import Collection, Iterable, Set
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta

Call = tuple[str, str]  # caller, called service
FOREVER = datetime.max.replace(tzinfo=UTC)


@dataclass(frozen=True)
class Alert:
    """One firing of an alert rule for a service."""

    name: str
    service: str
    severity: str
    summary: str
    starts_at: datetime
    ends_at: datetime | None = None  # None while it fires
    incident: str | None = None

    @property
    def fingerprint(self) -> str:
        """What is wrong and where. The same alert has it again when it comes back."""
        return hashlib.sha256(f"{self.name}\0{self.service}".encode()).hexdigest()[:16]

    @property
    def key(self) -> tuple[str, datetime]:
        """Tells a repeated message from a new firing."""
        return self.fingerprint, self.starts_at


@dataclass
class Incident:
    """Alerts to file: under an incident that exists, or under a new one, without an id yet."""

    id: str | None
    alerts: list[Alert]
    merged: set[str] = field(default_factory=set)  # incidents that this one replaces


def related(a: Alert, b: Alert, calls: Set[Call], window: timedelta) -> bool:
    """Whether two alerts belong together: one service calls the other, at about the same time."""
    if a.incident and a.incident == b.incident:
        return True
    pair = (a.service, b.service)
    near = a.service == b.service or pair in calls or pair[::-1] in calls
    first, second = sorted((a, b), key=lambda alert: alert.starts_at)
    return near and second.starts_at - window <= (first.ends_at or FOREVER)


def group(alerts: Iterable[Alert], calls: Set[Call], window: timedelta) -> list[list[Alert]]:
    """Alerts that are related, also through other alerts, are one group."""
    groups: list[list[Alert]] = []
    for alert in alerts:
        joined, others = [alert], []
        for found in groups:
            if any(related(alert, other, calls, window) for other in found):
                joined += found
            else:
                others.append(found)
        groups = [*others, joined]
    return groups


def file_alerts(
    alerts: Collection[Alert], sent: Collection[str], calls: Set[Call], window: timedelta
) -> list[Incident]:
    """Where alerts without an incident go. Only incidents that change are returned.

    An incident in `sent` has a task of the commander, so it is never merged into another.
    """
    found = []
    for members in group(alerts, calls, window):
        ids = sorted({alert.incident for alert in members if alert.incident})
        started = [id_ for id_ in ids if id_ in sent]
        target = next(iter(started or ids), None)
        merged = set(ids) - set(started) - {target}
        moving = [a for a in members if a.incident is None or a.incident in merged]
        if moving:
            cleared = [replace(alert, incident=None) for alert in moving]
            found.append(Incident(target, cleared, {id_ for id_ in merged if id_}))
    return found


def incident_text(incident: str, alerts: Collection[Alert]) -> str:
    """The incident as the commander's prompt expects it; an alert that came back is told once."""
    ordered = sorted(alerts, key=lambda alert: alert.starts_at)
    latest = {alert.fingerprint: alert for alert in ordered}
    started = ordered[0].starts_at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    lines = [f"- {alert.name}: {alert.summary}" for alert in latest.values()]
    return "\n".join([f"Incident {incident}", f"Started: {started}", "Alerts:", *lines])
