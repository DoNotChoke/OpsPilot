"""End-to-end check of the core profile: OTLP in through the Collector, out of all backends."""

import base64
import json
import secrets
import time
import urllib.parse
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.integration.support import eventually, http, kubectl_json, port_forward, prom

pytestmark = pytest.mark.integration

ROOT = Path(__file__).parents[2]

SERVICES = {
    "otel-collector": 4318,
    "kps-prometheus": 9090,
    "loki": 3100,
    "tempo": 3200,
    "grafana": 80,
}


@dataclass
class Smoke:
    """Identifiers of the telemetry sent by one test run."""

    run_id: str
    trace_id: str


@pytest.fixture(scope="module")
def urls() -> Iterator[dict[str, str]]:
    """Port-forward the observability services."""
    with port_forward("observability", SERVICES) as result:
        yield result


@pytest.fixture(scope="module")
def smoke(urls: dict[str, str]) -> Smoke:
    """Send one trace across two services, one log and one metric through the Collector."""
    ids = Smoke(run_id=secrets.token_hex(6), trace_id=secrets.token_hex(16))
    now = time.time_ns()
    client_span, server_span = secrets.token_hex(8), secrets.token_hex(8)

    def resource(service: str) -> dict[str, Any]:
        """OTLP resource with a service.name."""
        return {"attributes": [{"key": "service.name", "value": {"stringValue": service}}]}

    def span(service: str, span_id: str, parent: str, kind: int) -> dict[str, Any]:
        """One 50 ms span of the smoke trace."""
        body = {
            "traceId": ids.trace_id,
            "spanId": span_id,
            "parentSpanId": parent,
            "name": "smoke",
            "kind": kind,
            "startTimeUnixNano": str(now - 50_000_000),
            "endTimeUnixNano": str(now),
        }
        return {"resource": resource(service), "scopeSpans": [{"spans": [body]}]}

    run_attr = [{"key": "run_id", "value": {"stringValue": ids.run_id}}]
    log = {
        "timeUnixNano": str(now),
        "severityText": "INFO",
        "body": {"stringValue": f"smoke {ids.run_id}"},
        "traceId": ids.trace_id,
        "spanId": client_span,
    }
    point = {"timeUnixNano": str(now), "asDouble": 1, "attributes": run_attr}
    front = resource("smoke-frontend")
    payloads = {
        "traces": {
            "resourceSpans": [
                span("smoke-frontend", client_span, "", 3),
                span("smoke-backend", server_span, client_span, 2),
            ]
        },
        "logs": {"resourceLogs": [{"resource": front, "scopeLogs": [{"logRecords": [log]}]}]},
        "metrics": {
            "resourceMetrics": [
                {
                    "resource": front,
                    "scopeMetrics": [
                        {"metrics": [{"name": "opspilot_smoke", "gauge": {"dataPoints": [point]}}]}
                    ],
                }
            ]
        },
    }
    for signal, payload in payloads.items():
        http(f"{urls['otel-collector']}/v1/{signal}", payload)
    return ids


def shop_rule_names() -> set[str]:
    """Names of the alerts and recorded series in git."""
    spec = yaml.safe_load((ROOT / "observability/rules/shop.yaml").read_text())["spec"]
    return {r.get("alert") or r["record"] for g in spec["groups"] for r in g["rules"]}


def test_metric_reaches_prometheus(urls: dict[str, str], smoke: Smoke) -> None:
    """The OTLP metric is queryable with its service as the job label."""
    result = eventually(lambda: prom(urls, f'opspilot_smoke{{run_id="{smoke.run_id}"}}'))
    assert result[0]["metric"]["job"] == "smoke-frontend"


def test_log_reaches_loki_with_trace_id(urls: dict[str, str], smoke: Smoke) -> None:
    """The log is found by service and carries the trace id used for log-to-trace links."""
    query = f'{{service_name="smoke-frontend"}} |= "{smoke.run_id}"'
    params = urllib.parse.urlencode({"query": query, "since": "10m"})
    url = f"{urls['loki']}/loki/api/v1/query_range?{params}"
    result = eventually(lambda: http(url)["data"]["result"])
    assert result[0]["stream"]["trace_id"] == smoke.trace_id


def test_trace_reaches_tempo(urls: dict[str, str], smoke: Smoke) -> None:
    """Tempo returns the trace with spans from both services."""
    trace = json.dumps(eventually(lambda: http(f"{urls['tempo']}/api/traces/{smoke.trace_id}")))
    assert "smoke-frontend" in trace
    assert "smoke-backend" in trace


def test_service_graph_has_the_edge(urls: dict[str, str], smoke: Smoke) -> None:
    """Tempo's metrics-generator writes the frontend -> backend edge to Prometheus."""
    edge = '{client="smoke-frontend",server="smoke-backend"}'
    assert eventually(lambda: prom(urls, f"traces_service_graph_request_total{edge}"))


def test_cluster_dashboard_metrics_exist(urls: dict[str, str]) -> None:
    """The recording rule behind "Compute Resources / Cluster" has data for our namespaces."""
    rule = "node_namespace_pod_container:container_memory_working_set_bytes"
    result = eventually(lambda: prom(urls, f"sum by (namespace) ({rule})"))
    assert {"argocd", "observability"} <= {r["metric"]["namespace"] for r in result}


def test_shop_alert_rules_run_without_errors(urls: dict[str, str]) -> None:
    """Prometheus has loaded every rule of the shop and can evaluate it."""
    groups = http(f"{urls['kps-prometheus']}/api/v1/rules")["data"]["groups"]
    rules = [r for g in groups if g["name"].startswith("shop-") for r in g["rules"]]
    assert {r["name"] for r in rules} == shop_rule_names()
    assert {r["name"]: r.get("lastError") for r in rules if r["health"] != "ok"} == {}


@pytest.mark.parametrize(
    "path",
    [
        "datasources/uid/prometheus/health",
        "datasources/uid/loki/health",
        "datasources/uid/tempo/health",
        "alertmanager/alertmanager/api/v2/status",  # browser-side plugin: no health endpoint
    ],
)
def test_grafana_reaches_datasource(urls: dict[str, str], path: str) -> None:
    """Grafana can reach each provisioned datasource with the generated admin password."""
    secret = kubectl_json("observability", "get", "secret", "grafana-admin")
    password = base64.b64decode(secret["data"]["admin-password"]).decode()
    token = base64.b64encode(f"admin:{password}".encode()).decode()
    reply = http(f"{urls['grafana']}/api/{path}", headers={"Authorization": f"Basic {token}"})
    assert reply.get("status") == "OK" or "cluster" in reply
