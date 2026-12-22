"""End-to-end check of the core profile: OTLP in through the Collector, out of all backends."""

import base64
import json
import re
import secrets
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any

import pytest

pytestmark = pytest.mark.integration

KUBECTL = ["kubectl", "--context", "kind-opspilot", "-n", "observability"]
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


def http(url: str, body: Any = None, headers: dict[str, str] | None = None) -> Any:
    """GET, or POST JSON when a body is given, and decode the JSON response."""
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(
        url, data=data, headers={"Content-Type": "application/json", **(headers or {})}
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.loads(response.read() or b"{}")


def eventually(check: Callable[[], Any], timeout: float = 90) -> Any:
    """Poll until `check` returns something truthy; fail with the last error otherwise."""
    deadline = time.monotonic() + timeout
    last: object = None
    while time.monotonic() < deadline:
        try:
            if last := check():
                return last
        except urllib.error.HTTPError as err:
            last = err
        time.sleep(2)
    pytest.fail(f"no data within {timeout}s; last result: {last!r}")


@pytest.fixture(scope="module")
def urls() -> Iterator[dict[str, str]]:
    """Port-forward every service to a free local port."""
    ready = subprocess.run([*KUBECTL, "get", "svc"], capture_output=True, text=True, check=False)
    if ready.returncode != 0:
        pytest.skip(f"kind-opspilot is not reachable: {ready.stderr.strip()[-200:]}")
    processes, result = [], {}
    try:
        for service, port in SERVICES.items():
            process = subprocess.Popen(
                [*KUBECTL, "port-forward", f"svc/{service}", f":{port}"],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )
            processes.append(process)
            assert process.stdout is not None
            line = process.stdout.readline()
            match = re.search(r"127\.0\.0\.1:(\d+)", line)
            assert match, f"{service}: {line}"
            result[service] = f"http://127.0.0.1:{match.group(1)}"
        yield result
    finally:
        for process in processes:
            process.terminate()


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


def prom(urls: dict[str, str], query: str) -> Any:
    """Run an instant PromQL query and return its result list."""
    params = urllib.parse.urlencode({"query": query})
    return http(f"{urls['kps-prometheus']}/api/v1/query?{params}")["data"]["result"]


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
    raw = subprocess.run(
        [*KUBECTL, "get", "secret", "grafana-admin", "-o", "json"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    password = base64.b64decode(json.loads(raw)["data"]["admin-password"]).decode()
    token = base64.b64encode(f"admin:{password}".encode()).decode()
    reply = http(f"{urls['grafana']}/api/{path}", headers={"Authorization": f"Basic {token}"})
    assert reply.get("status") == "OK" or "cluster" in reply
