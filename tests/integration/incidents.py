"""The shop's alerts as an incident, for tests with real faults and the real model."""

import urllib.error
from datetime import datetime
from typing import Any

from llm.client import Settings
from services.alert_bridge import grouping
from services.alert_bridge.grouping import Alert
from tests.integration.support import http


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
