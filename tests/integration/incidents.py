"""The shop's alerts as an incident, for tests with real faults and the real model."""

import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta
from typing import Any

from llm.client import Settings
from services.alert_bridge import grouping
from services.alert_bridge.grouping import Alert
from tests.integration.a2a import USER
from tests.integration.support import http, prom


def no_model() -> str:
    """Why the real model cannot be asked; empty if it can."""
    settings = Settings()
    if not settings.base_url:
        return "LLM_BASE_URL is not set"
    key = settings.api_key.get_secret_value()
    try:
        http(f"{settings.base_url.rstrip('/')}/models", None, {"Authorization": f"Bearer {key}"})
    except (urllib.error.URLError, OSError) as err:
        return f"the model does not answer, is the tunnel open? {err}"
    return ""


def shop_alerts(alertmanager: str) -> list[dict[str, Any]]:
    """Alerts about the shop that fire now."""
    found = http(f"{alertmanager}/api/v2/alerts?active=true")
    return [a for a in found if a["labels"]["alertname"].startswith("Shop")]


def calm(urls: dict[str, str]) -> bool:
    """Whether the next alert opens a new incident: none fired for over 2 minutes."""
    recent = 'count_over_time(ALERTS{alertname=~"Shop.+",alertstate="firing"}[150s])'
    return not prom(urls, recent)


def incident_text(incident_id: str, alerts: list[dict[str, Any]]) -> str:
    """The alerts of Alertmanager's API as the text that alert-bridge sends."""
    found = [
        Alert(
            name=a["labels"]["alertname"],
            service=a["labels"]["service"],
            severity=a["labels"]["severity"],
            summary=a["annotations"]["summary"],
            starts_at=datetime.fromisoformat(a["startsAt"]),
        )
        for a in alerts
    ]
    return grouping.incident_text(incident_id, found)


def silence(alertmanager: str, minutes: int) -> None:
    """Keep the shop's alerts from alert-bridge; they are still listed as firing."""
    now = datetime.now(UTC)
    matcher = {"name": "alertname", "value": "Shop.+", "isRegex": True, "isEqual": True}
    body = {
        "matchers": [matcher],
        "startsAt": now.isoformat(),
        "endsAt": (now + timedelta(minutes=minutes)).isoformat(),
        "createdBy": USER,
        "comment": "tests that need no agents",
    }
    http(f"{alertmanager}/api/v2/silences", body)


def end_silences(alertmanager: str, longer_than: int = 0) -> None:
    """End the silences of tests that would last for more than some minutes."""
    limit = datetime.now(UTC) + timedelta(minutes=longer_than)
    for found in http(f"{alertmanager}/api/v2/silences"):
        ours = found["createdBy"] == USER and found["status"]["state"] == "active"
        if ours and datetime.fromisoformat(found["endsAt"]) > limit:
            url = f"{alertmanager}/api/v2/silence/{found['id']}"
            urllib.request.urlopen(urllib.request.Request(url, method="DELETE"), timeout=10).close()
