"""POST /alerts for Alertmanager, GET /incidents for people and the eval harness."""

import logging
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Literal

from opentelemetry import metrics
from pydantic import BaseModel, TypeAdapter, ValidationError
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from services.alert_bridge.grouping import Alert, Call
from services.alert_bridge.store import Record, Store
from services.common.app import Background, add_basics
from services.common.http import BackendError

logger = logging.getLogger(__name__)
ALERTS = metrics.get_meter(__name__).create_counter(
    "alert_bridge_alerts", description="Alerts received, repeated ones too"
)


class WebhookAlert(BaseModel):
    """One alert as Alertmanager sends it."""

    status: Literal["firing", "resolved"]
    labels: dict[str, str]
    annotations: dict[str, str] = {}
    startsAt: datetime
    endsAt: datetime


class Webhook(BaseModel):
    """The message of Alertmanager."""

    alerts: list[WebhookAlert]


def to_alert(found: WebhookAlert) -> Alert:
    """Our form of an alert."""
    name = found.labels["alertname"]
    return Alert(
        name=name,
        service=found.labels["service"],
        severity=found.labels.get("severity", "unknown"),
        summary=found.annotations.get("summary", name),
        starts_at=found.startsAt,
        ends_at=found.endsAt if found.status == "resolved" else None,
    )


def create_app(
    store: Store, calls: Callable[[], Awaitable[set[Call]]], background: Background = ()
) -> Starlette:
    """The HTTP app; `calls` tells which services call each other."""

    async def receive(request: Request) -> Response:
        """Store a message. Alertmanager repeats it after a 5xx, but not after a 4xx."""
        try:
            message = Webhook.model_validate_json(await request.body())
        except ValidationError as err:
            logger.warning("not a message of Alertmanager", extra={"errors": err.error_count()})
            return JSONResponse({"error": "not a message of Alertmanager"}, 400)
        known = [a for a in message.alerts if {"alertname", "service"} <= a.labels.keys()]
        if skipped := len(message.alerts) - len(known):
            logger.warning("alerts without a service", extra={"skipped": skipped})
        try:
            opened = await store.receive([to_alert(a) for a in known], await calls())
        except BackendError as err:
            logger.warning("alerts not stored", extra={"error": str(err)})
            return JSONResponse({"error": str(err)}, 503)
        ALERTS.add(len(known))
        logger.info("alerts", extra={"received": len(known), "opened": opened})
        return JSONResponse({"opened": opened})

    async def incidents(_: Request) -> Response:
        """The newest incidents with their alerts."""
        try:
            records = await store.recent()
        except BackendError as err:
            return JSONResponse({"error": str(err)}, 503)
        shown = TypeAdapter(list[Record]).dump_python(records, mode="json")
        return JSONResponse(shown)

    routes = [Route("/alerts", receive, methods=["POST"]), Route("/incidents", incidents)]
    return add_basics(Starlette(routes=routes), background)
