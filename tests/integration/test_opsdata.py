"""opsdata-mcp on the real cluster: through the gateway, from real Prometheus data."""

import base64
import json
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx2
import pytest
from jsonschema import Draft202012Validator
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from services.opsdata_mcp.backends.prometheus import PrometheusHealth, expressions, usual_value
from target.injector import KindCluster, TruthStore, inject, load_scenario
from tests.integration.a2a import answer_text, ask
from tests.integration.support import eventually, http, kubectl_json, port_forward, prom

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[2]
SCHEMA = json.loads((ROOT / "contracts/service_health.schema.json").read_text())


@pytest.fixture(scope="module")
def urls() -> Iterator[dict[str, str]]:
    """Port-forward the gateway, kagent, Prometheus and Tempo."""
    with (
        port_forward("agentgateway", {"gateway": 8080}) as gateway,
        port_forward("kagent", {"kagent-controller": 8083}) as kagent,
        port_forward("observability", {"kps-prometheus": 9090, "tempo": 3200}) as backends,
    ):
        yield gateway | kagent | backends


async def health(urls: dict[str, str], service: str, window: str = "15m") -> Any:
    """Call the tool with the `test` client's key."""
    data = kubectl_json("agentgateway", "get", "secret", "gateway-clients")["data"]["test"]
    key = json.loads(base64.b64decode(data))["key"]
    async with (
        httpx2.AsyncClient(headers={"Authorization": f"Bearer {key}"}, timeout=20) as web,
        Client(streamable_http_client(f"{urls['gateway']}/mcp/opsdata", http_client=web)) as client,
    ):
        return await client.call_tool("get_service_health", {"service": service, "window": window})


async def test_payment_health_is_live_and_matches_the_contract(urls: dict[str, str]) -> None:
    """The acceptance test of T19."""
    result = await health(urls, "payment")
    assert not result.is_error, result.content
    value = result.structured_content
    Draft202012Validator(SCHEMA).validate(value)
    assert value["rate"] > 0
    assert 0 < value["p50_ms"] <= value["p99_ms"]
    assert 0 < value["memory_saturation"] < 1
    assert value["cpu_saturation"] is None  # payment has no CPU limit


async def test_every_shop_service_can_be_asked(urls: dict[str, str]) -> None:
    """The error lists the names; each of them must give a valid answer."""
    unknown = await health(urls, "nope")
    assert unknown.is_error
    names = unknown.content[0].text.split("known: ")[1].split(", ")
    assert {"payment", "checkout", "ad", "recommendation"} <= set(names)
    backend = PrometheusHealth(urls["kps-prometheus"], "shop")
    for name in names:
        answer = (await backend.get_service_health(name, "15m")).model_dump(mode="json")
        Draft202012Validator(SCHEMA).validate(answer)


async def test_healthy_latency_is_resolved_below_100_ms(urls: dict[str, str]) -> None:
    """With Tempo's default buckets every healthy p99 was 99 ms."""
    p50 = usual_value(expressions("payment", "5m", "shop")["p50_ms"], "1m")
    assert float(prom(urls, p50)[0]["value"][1]) < 40


def test_an_agent_reaches_the_tool_through_the_gateway(urls: dict[str, str]) -> None:
    """kagent sends its key but no trace context, so the trace begins at the gateway."""
    prompt = 'CALL get_service_health {"service": "payment"}'
    task = ask(urls["kagent-controller"], "k8s-smoke", prompt)
    assert task["status"]["state"] == "completed"
    assert "server_p99_ms" in answer_text(task)

    query = (
        '{resource.service.name="gateway"} >> '
        '{resource.service.name="opsdata-mcp" && name="tools/call get_service_health"}'
    )
    start = {"start": str(int(time.time()) - 300), "end": str(int(time.time()) + 60)}
    params = str(httpx2.QueryParams({"q": query, **start}))
    eventually(lambda: http(f"{urls['tempo']}/api/search?{params}").get("traces"))


def test_tool_calls_are_measured(urls: dict[str, str]) -> None:
    """Prometheus scrapes the pod."""
    query = 'sum(mcp_tool_duration_seconds_count{tool="get_service_health",outcome="ok"})'
    eventually(lambda: prom(urls, query))


async def test_a_short_fault_does_not_become_normal(urls: dict[str, str]) -> None:
    """Evals inject one fault after another, so the usual value must ignore a few bad minutes."""
    prometheus = PrometheusHealth(urls["kps-prometheus"], "shop")
    bad = "(vector(1600) and on() (vector(time()) % 3600 < 600)) or vector(20)"
    [usual] = await prometheus.query(usual_value(bad, "3m"))
    assert float(usual["value"][1]) == 20


async def test_a_network_delay_is_visible(urls: dict[str, str], tmp_path: Path) -> None:
    """S01: the callers of payment wait, payment itself is as fast as before."""
    if TruthStore().active.exists():
        pytest.skip("a fault is already active (make chaos-stop)")
    backend = PrometheusHealth(urls["kps-prometheus"], "shop")
    query = expressions("payment", "1m", "shop")
    seen = []

    def p50() -> float:
        """What the callers of payment waited in the last minute."""
        return float(prom(urls, query["p50_ms"])[0]["value"][1])

    def observe(_: float) -> None:
        """Runs instead of sleeping, while the fault is active."""
        eventually(lambda: p50() > 700, timeout=150)
        seen.append(float(prom(urls, query["server_p99_ms"])[0]["value"][1]))

    eventually(lambda: p50() < 100, timeout=150)  # an earlier fault may still show
    inject(load_scenario("S01"), 600, KindCluster(), TruthStore(tmp_path), sleep=observe)
    assert seen[0] < 200
    after = await backend.get_service_health("payment", "3m")
    assert after.anomaly_signal == "p99_ms"
    assert after.anomaly_score > 0.7
