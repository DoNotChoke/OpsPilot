"""opsdata-mcp on the real cluster: through the gateway, from real Prometheus data."""

import asyncio
import base64
import json
import subprocess
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx2
import pytest
from jsonschema import Draft202012Validator
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from services.common.prometheus import Prometheus, expressions
from services.opsdata_mcp.backends.prometheus import (
    PrometheusHealth,
    usual_value,
)
from target.injector import KindCluster, TruthStore, inject, load_scenario, with_variant
from tests.integration.a2a import answer_text, ask
from tests.integration.support import KUBECTL, eventually, http, kubectl_json, port_forward, prom

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("no_commander")]

ROOT = Path(__file__).resolve().parents[2]
CONTRACTS = {
    "get_service_health": "service_health",
    "get_topology": "topology",
    "get_recent_changes": "recent_changes",
    "search_logs": "log_search",
    "get_trace_exemplars": "trace_exemplars",
}
FLAG = "imageSlowLoad"  # has no effect without a real browser


@pytest.fixture(scope="module")
def urls() -> Iterator[dict[str, str]]:
    """Port-forward the gateway, kagent, the server, Prometheus and Tempo."""
    with (
        port_forward("agentgateway", {"gateway": 8080}) as gateway,
        port_forward("kagent", {"kagent-controller": 8083}) as kagent,
        port_forward("opspilot", {"opsdata-mcp": 8000}) as opsdata,
        port_forward("observability", {"kps-prometheus": 9090, "tempo": 3200}) as backends,
    ):
        yield gateway | kagent | opsdata | backends


async def call(url: str, tool: str, key: str = "", **arguments: Any) -> Any:
    """Call a tool of the server at a URL."""
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    async with (
        httpx2.AsyncClient(headers=headers, timeout=20) as web,
        Client(streamable_http_client(url, http_client=web)) as client,
    ):
        return await client.call_tool(tool, arguments)


def valid(tool: str, result: Any) -> Any:
    """The answer of a tool, checked against its contract."""
    assert not result.is_error, result.content
    schema = json.loads((ROOT / f"contracts/{CONTRACTS[tool]}.schema.json").read_text())
    Draft202012Validator(schema).validate(result.structured_content)
    return result.structured_content


async def ask_tool(urls: dict[str, str], tool: str, **arguments: Any) -> Any:
    """Ask the server directly, since the gateway allows 120 requests per minute."""
    return valid(tool, await call(f"{urls['opsdata-mcp']}/mcp", tool, **arguments))


async def change_of(urls: dict[str, str], kind: str, target: str, detail: str) -> Any:
    """Wait until a new change is reported; the list also has those of an earlier test."""
    for _ in range(20):
        found = (await ask_tool(urls, "get_recent_changes", since="5m"))["changes"]
        for change in found:
            same = (change["kind"], change["target"]) == (kind, target)
            if same and detail in change["detail"] and age(change["ts"]) < 60:
                return change
        await asyncio.sleep(3)
    pytest.fail(f"no {kind} of {target}; last answer: {found}")


def kubectl(*args: str) -> None:
    """Change the shop."""
    subprocess.run([*KUBECTL, "-n", "shop", *args], check=True, capture_output=True)


def age(ts: str) -> float:
    """Seconds since a UTC time."""
    return (datetime.now(UTC) - datetime.fromisoformat(ts)).total_seconds()


async def test_payment_health_is_live_and_matches_the_contract(urls: dict[str, str]) -> None:
    """The acceptance test of T19, through the gateway."""
    tool = "get_service_health"
    data = kubectl_json("agentgateway", "get", "secret", "gateway-clients")["data"]["test"]
    key = json.loads(base64.b64decode(data))["key"]
    gateway = f"{urls['gateway']}/mcp/opsdata"
    value = valid(tool, await call(gateway, tool, key, service="payment"))
    assert value["rate"] > 0
    assert 0 < value["p50_ms"] <= value["p99_ms"]
    assert 0 < value["memory_saturation"] < 1
    assert value["cpu_saturation"] is None  # payment has no CPU limit


async def test_every_shop_service_can_be_asked(urls: dict[str, str]) -> None:
    """The error lists the names; each of them must give a valid answer."""
    unknown = await call(f"{urls['opsdata-mcp']}/mcp", "get_service_health", service="nope")
    assert unknown.is_error
    names = unknown.content[0].text.split("known: ")[1].split(", ")
    assert {"payment", "checkout", "ad", "recommendation"} <= set(names)
    tools = [tool for tool in CONTRACTS if tool != "get_recent_changes"]
    for name in names:
        for tool in tools:
            await ask_tool(urls, tool, service=name)


async def test_healthy_latency_is_resolved_below_100_ms(urls: dict[str, str]) -> None:
    """With Tempo's default buckets every healthy p99 was 99 ms."""
    p50 = usual_value(expressions("payment", "5m", "shop")["p50_ms"], "1m")
    assert float(prom(urls, p50)[0]["value"][1]) < 40


async def test_checkout_depends_on_payment(urls: dict[str, str]) -> None:
    """The acceptance test of get_topology."""
    value = await ask_tool(urls, "get_topology", service="checkout")
    assert value["upstream"] == ["frontend"]
    assert {"payment", "cart", "currency", "shipping"} <= set(value["downstream"])
    [edge] = [edge for edge in value["edges"] if edge["to"] == "payment"]
    assert edge["from"] == "checkout" and edge["calls"] > 0 and edge["p99_ms"] > 0
    names = set(value["upstream"] + value["downstream"])
    assert not names & {"user", "gateway", "opsdata-mcp"}


async def test_logs_can_be_searched(urls: dict[str, str]) -> None:
    """Any case; similar lines are one entry."""
    value = await ask_tool(urls, "search_logs", service="checkout", query="ORDER placed")
    [first, *_] = value["logs"]
    assert first["message"].startswith("Order placed")
    assert first["count"] > 1 and len(value["logs"]) < value["scanned"]


@pytest.mark.parametrize("query", ['"} | x', "\\", "`", "a\nb", "[(*", "{{.x}}", "😀", "\x00"])
async def test_loki_accepts_any_text(urls: dict[str, str], query: str) -> None:
    """Escaped for the string and for the pattern: an ordinary search without a match."""
    assert (await ask_tool(urls, "search_logs", service="checkout", query=query))["logs"] == []


async def test_slow_requests_are_shown_with_their_path(urls: dict[str, str]) -> None:
    """From the entry of the shop to payment."""
    arguments = {"service": "payment", "only_errors": False}
    value = await ask_tool(urls, "get_trace_exemplars", **arguments)
    assert len(value["traces"]) == 5
    for trace in value["traces"]:
        services = [hop["service"] for hop in trace["path"]]
        assert services[0] == "frontend-proxy" and "payment" in services
        assert trace["duration_ms"] < 60_000


async def test_changes_are_reported_with_kind_and_time(
    urls: dict[str, str], tmp_path: Path
) -> None:
    """A flag, a scaling and S05, a bad deploy. Nothing says that they were injected."""
    if TruthStore().active.exists():
        pytest.skip("a fault is already active (make chaos-stop)")
    config = kubectl_json("shop", "get", "configmap", "flagd-config")["data"]["demo.flagd.json"]
    seen = []

    def patch(variant: str) -> None:
        """Set the flag."""
        data = {"data": {"demo.flagd.json": with_variant(config, FLAG, variant)}}
        kubectl("patch", "configmap", "flagd-config", "--type=merge", "-p", json.dumps(data))

    try:
        patch("5sec")
        kubectl("scale", "deployment/image-provider", "--replicas=2")
        seen.append(await change_of(urls, "flag", FLAG, "off -> 5sec"))
        seen.append(await change_of(urls, "scale", "image-provider", "1 -> 2"))
    finally:
        patch("off")
        kubectl("scale", "deployment/image-provider", "--replicas=1")
    await asyncio.to_thread(
        inject,
        load_scenario("S05"),
        10,
        KindCluster(),
        TruthStore(tmp_path),
    )
    seen.append(await change_of(urls, "deploy", "currency", "hotfix1 -> "))
    assert all(0 <= age(change["ts"]) < 120 for change in seen), seen
    everything = json.dumps(await ask_tool(urls, "get_recent_changes")).lower()
    assert [word for word in ("chaos", "inject", "inj-", "scenario") if word in everything] == []


@pytest.mark.parametrize("tool", CONTRACTS)
async def test_tools_answer_fast_enough(urls: dict[str, str], tool: str) -> None:
    """ROADMAP: p95 below 500 ms, measured in the server without its cache."""
    services = ["payment", "checkout", "frontend", "cart", "product-catalog", "shipping"]
    since = "since" if tool == "get_recent_changes" else "window"
    for service in services:
        for minutes in (11, 12, 13):
            await ask_tool(urls, tool, service=service, **{since: f"{minutes}m"})
    query = (
        f'histogram_quantile(0.95, sum by (le) (mcp_tool_duration_seconds_bucket{{tool="{tool}"}}))'
    )
    assert eventually(lambda: prom(urls, f"{query} < 0.5"))


def test_an_agent_reaches_the_tool_through_the_gateway(urls: dict[str, str]) -> None:
    """kagent sends its key but no trace context, so the trace begins at the gateway."""
    prompt = 'CALL get_service_health {"service": "payment"}'
    task = ask(urls["kagent-controller"], "stub-smoke", prompt)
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
    prometheus = Prometheus(urls["kps-prometheus"], "shop")
    bad = "(vector(1600) and on() (vector(time()) % 3600 < 600)) or vector(20)"
    [usual] = await prometheus.query(usual_value(bad, "3m"))
    assert float(usual["value"][1]) == 20


async def test_a_network_delay_is_visible(urls: dict[str, str], tmp_path: Path) -> None:
    """S01: the callers of payment wait, payment itself is as fast as before."""
    if TruthStore().active.exists():
        pytest.skip("a fault is already active (make chaos-stop)")
    backend = PrometheusHealth(Prometheus(urls["kps-prometheus"], "shop"))
    query = expressions("payment", "1m", "shop")
    seen = []

    def p50() -> float:
        """What the callers of payment waited in the last minute."""
        return float(prom(urls, query["p50_ms"])[0]["value"][1])

    def observe(_: float) -> None:
        """Runs instead of sleeping, while the fault is active."""
        eventually(lambda: p50() > 700, timeout=150)
        seen.append(float(prom(urls, query["server_p99_ms"].replace("0.99", "0.5"))[0]["value"][1]))

    eventually(lambda: p50() < 100, timeout=150)  # an earlier fault may still show
    inject(load_scenario("S01"), 600, KindCluster(), TruthStore(tmp_path), sleep=observe)
    assert seen[0] < 200
    after = await backend.get_service_health("payment", "3m")
    assert after.anomaly_signal == "p99_ms"
    assert after.anomaly_score > 0.7
