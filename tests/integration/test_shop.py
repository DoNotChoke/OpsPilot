"""The OTel Demo shop is up, observable, and matches what target/README.md documents."""

import json
import re
import urllib.parse
import urllib.request
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.integration.support import eventually, http, kubectl_json, port_forward, prom

pytestmark = pytest.mark.integration

README = Path(__file__).resolve().parents[2] / "target" / "README.md"
# Services that must show up in traces; the rest are datastores or do not emit spans.
TRACED = {
    "ad",
    "cart",
    "checkout",
    "currency",
    "email",
    "frontend",
    "frontend-proxy",
    "payment",
    "product-catalog",
    "quote",
    "recommendation",
    "shipping",
}


@pytest.fixture(scope="module")
def urls() -> Iterator[dict[str, str]]:
    """Port-forward the metric and log backends."""
    with port_forward("observability", {"kps-prometheus": 9090, "loki": 3100}) as result:
        yield result


def documented(section: str) -> set[str]:
    """Names in the first column of a README table, by section heading."""
    text = README.read_text().split(f"## {section}\n", 1)[1].split("\n## ", 1)[0]
    return set(re.findall(r"^\| `([\w-]+)` \|", text, flags=re.MULTILINE))


def test_frontend_returns_200() -> None:
    """The shop's home page is served through the proxy."""
    with (
        port_forward("shop", {"frontend-proxy": 8080}) as shop,
        urllib.request.urlopen(shop["frontend-proxy"], timeout=15) as page,
    ):
        assert page.status == 200


def test_readme_lists_the_deployed_services() -> None:
    """target/README.md names exactly the Deployments in namespace shop."""
    items = kubectl_json("shop", "get", "deployments")["items"]
    assert documented("Services") == {d["metadata"]["name"] for d in items}


def test_readme_lists_the_real_flags() -> None:
    """target/README.md names exactly the flags in the flagd ConfigMap."""
    config = kubectl_json("shop", "get", "configmap", "flagd-config")["data"]["demo.flagd.json"]
    assert documented("Feature flags") == set(json.loads(config)["flags"])


def test_service_graph_shows_the_checkout_path(urls: dict[str, str]) -> None:
    """The topology agents rely on is in the service graph metrics."""
    expected = {("frontend", "checkout"), ("checkout", "payment"), ("checkout", "shipping")}

    def edges() -> bool:
        """Whether every expected edge has been observed."""
        rows = prom(urls, "sum by (client, server) (traces_service_graph_request_total)")
        return expected <= {(r["metric"].get("client"), r["metric"].get("server")) for r in rows}

    assert eventually(edges)


def test_every_service_has_span_metrics(urls: dict[str, str]) -> None:
    """Rate, errors and duration can be computed for each instrumented service."""
    query = "sum by (service) (traces_spanmetrics_latency_count)"
    assert eventually(lambda: {r["metric"]["service"] for r in prom(urls, query)} >= TRACED)


def test_shop_logs_reach_loki(urls: dict[str, str]) -> None:
    """The services on the checkout path send logs over OTLP."""
    query = 'sum by (service_name) (count_over_time({service_name=~".+"}[1h]))'
    params = urllib.parse.urlencode({"query": query})
    rows = http(f"{urls['loki']}/loki/api/v1/query?{params}")["data"]["result"]
    assert {"frontend", "checkout", "payment"} <= {r["metric"]["service_name"] for r in rows}
