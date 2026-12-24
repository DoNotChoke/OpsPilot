"""The shop's alerts as an incident, for tests with real faults and the real model."""

import urllib.error
from typing import Any

from llm.client import Settings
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
    """The incident as text, about as alert-bridge will send it (P1-09)."""
    start = min(a["startsAt"] for a in alerts)
    lines = [f"- {a['labels']['alertname']}: {a['annotations']['summary']}" for a in alerts]
    return "\n".join([f"Incident {incident_id}", f"Started: {start}", "Alerts:", *lines])
