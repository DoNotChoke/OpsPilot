"""Faults on the real cluster: visible in metrics or pod state, hidden from agents, cleaned up."""

import contextlib
import json
import subprocess
import time
import urllib.error
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from target.injector import CHAOS_NAMESPACE, KindCluster, TruthStore, inject, load_scenario
from tests.integration.support import KUBECTL, eventually, http, kubectl_json, port_forward, prom

pytestmark = pytest.mark.integration

# Seconds that checkout waits for payment. payment's own spans do not include network delay.
CALLS = 'traces_service_graph_request_client_seconds_{part}{{client="checkout",server="payment"}}'
ORDER = {
    "userId": "test-int",
    "email": "test@example.com",
    "address": {
        "streetAddress": "1 Main St",
        "zipCode": "94043",
        "city": "Mountain View",
        "state": "CA",
        "country": "United States",
    },
    "userCurrency": "USD",
    "creditCard": {
        "creditCardNumber": "4432-8015-6152-0454",
        "creditCardCvv": 672,
        "creditCardExpirationMonth": 1,
        "creditCardExpirationYear": 2030,
    },
}


@pytest.fixture(scope="module")
def urls() -> Iterator[dict[str, str]]:
    """Port-forward Prometheus and the shop; skip without Chaos Mesh or during another fault."""
    kubectl_json(CHAOS_NAMESPACE, "get", "networkchaos")
    if TruthStore().active.exists():
        pytest.skip("a fault is already active (make chaos-stop)")
    with (
        port_forward("observability", {"kps-prometheus": 9090}) as metrics,
        port_forward("shop", {"frontend-proxy": 8080}) as shop,
    ):
        yield metrics | shop


def order_seconds(urls: dict[str, str]) -> float:
    """Place one order and return how long the shop took to charge and confirm it."""
    shop = urls["frontend-proxy"]
    product = http(f"{shop}/api/products")[0]["id"]
    item = {"productId": product, "quantity": 1}
    http(f"{shop}/api/cart", {"userId": ORDER["userId"], "item": item})
    start = time.monotonic()
    http(f"{shop}/api/checkout?currencyCode=USD", ORDER)
    return time.monotonic() - start


def totals(urls: dict[str, str]) -> tuple[float, float]:
    """Total seconds and number of checkout to payment calls so far."""
    seconds, count = (
        float(prom(urls, f"sum({CALLS.format(part=part)})")[0]["value"][1])
        for part in ("sum", "count")
    )
    return seconds, count


def chaos_events(since: datetime) -> list[str]:
    """Events in the shop that would tell an agent about the injection."""
    return [
        event["message"]
        for event in kubectl_json("shop", "get", "events")["items"]
        if "chaos" in json.dumps(event).lower()
        and event["lastTimestamp"]
        and datetime.fromisoformat(event["lastTimestamp"]) >= since.replace(microsecond=0)
    ]


def order_works(urls: dict[str, str]) -> bool:
    """Whether one order succeeds; a hanging order counts as a failure."""
    try:
        order_seconds(urls)
    except (urllib.error.HTTPError, TimeoutError):
        return False
    return True


def test_s01_delays_payment_and_leaves_no_trace_in_the_shop(
    urls: dict[str, str], tmp_path: Path
) -> None:
    """The delay shows up while active, no event in shop mentions it, and it ends afterwards."""
    assert min(order_seconds(urls) for _ in range(3)) < 0.4
    began = datetime.now(UTC)
    store = TruthStore(tmp_path)

    def observe(_: float) -> None:
        """Runs instead of sleeping, while the fault is active."""
        seconds, count = totals(urls)
        assert min(order_seconds(urls) for _ in range(5)) > 0.8

        def slow_calls() -> bool:
            """Whether Prometheus shows new calls that waited for about 800 ms."""
            now = totals(urls)
            return now[1] >= count + 3 and (now[0] - seconds) / (now[1] - count) > 0.6

        assert eventually(slow_calls)

    inject(load_scenario("S01"), 600, KindCluster(), store, sleep=observe)
    assert json.loads(store.records.read_text())["t_end"]
    assert kubectl_json(CHAOS_NAMESPACE, "get", "networkchaos")["items"] == []
    assert min(order_seconds(urls) for _ in range(3)) < 0.4

    assert chaos_events(began) == []


def test_ordinary_events_are_still_accepted_in_the_shop() -> None:
    """The policy that hides chaos events must not block the events agents rely on."""
    kubectl_json(CHAOS_NAMESPACE, "get", "networkchaos")
    for api_version, allowed in (("v1", True), ("chaos-mesh.org/v1alpha1", False)):
        event = {
            "apiVersion": "v1",
            "kind": "Event",
            "metadata": {"generateName": "policy-test-", "namespace": "shop"},
            "involvedObject": {"apiVersion": api_version, "kind": "Pod", "namespace": "shop"},
            "reason": "PolicyTest",
        }
        create = [*KUBECTL, "create", "--dry-run=server", "-f", "-"]
        result = subprocess.run(create, input=json.dumps(event), capture_output=True, text=True)
        assert (result.returncode == 0) is allowed, result.stderr


def shop_pods(service: str) -> list[Any]:
    """Pods of one shop service."""
    pods = kubectl_json("shop", "get", "pods", "-l", f"app.kubernetes.io/name={service}")
    return list(pods["items"])


def shop_config() -> tuple[str, dict[str, str]]:
    """The flag file and every deployed image, which a restore must bring back exactly."""
    flags = kubectl_json("shop", "get", "configmap", "flagd-config")["data"]["demo.flagd.json"]
    images = {
        d["metadata"]["name"]: d["spec"]["template"]["spec"]["containers"][0]["image"]
        for d in kubectl_json("shop", "get", "deployments")["items"]
    }
    return flags, images


def during(scenario: str, tmp_path: Path, observe: Callable[[], None]) -> None:
    """Run checks while a fault is active, then check that the shop's config is back."""
    before, began = shop_config(), datetime.now(UTC)
    fault = load_scenario(scenario)
    inject(fault, 600, KindCluster(), TruthStore(tmp_path), sleep=lambda _: observe())
    assert shop_config() == before
    assert chaos_events(began) == []
    if fault.chaos is not None:
        kinds = "networkchaos,dnschaos,stresschaos,podchaos,schedule"
        assert kubectl_json(CHAOS_NAMESPACE, "get", kinds)["items"] == []
    assert (tmp_path / "fault_injections.jsonl").exists()


def test_s05_bad_deploy_leaves_a_stuck_pod(urls: dict[str, str], tmp_path: Path) -> None:
    """The new pod cannot start, while the old one still serves orders."""

    def observe() -> None:
        """One pod is ready and one is not; orders still work."""
        ready = [p["status"]["containerStatuses"][0]["ready"] for p in shop_pods("currency")]
        assert sorted(ready) == [False, True]
        assert order_seconds(urls) < 1

    during("S05", tmp_path, observe)
    assert eventually(lambda: len(shop_pods("currency")) == 1)


def test_s06_makes_payments_fail(urls: dict[str, str], tmp_path: Path) -> None:
    """About half of the orders fail, and payment reports errors in its own metrics."""
    failed = (
        'sum(traces_spanmetrics_calls_total{service="payment",status_code="STATUS_CODE_ERROR"})'
    )

    def errors() -> float:
        """Failed payment calls so far."""
        rows = prom(urls, failed)
        return float(rows[0]["value"][1]) if rows else 0

    def observe() -> None:
        """Some orders fail, some succeed, and Prometheus sees it."""
        before = errors()
        assert {order_works(urls) for _ in range(20)} == {True, False}
        assert eventually(lambda: errors() > before)

    during("S06", tmp_path, observe)
    assert all(order_works(urls) for _ in range(5))


def test_s07_leaks_memory_until_recommendation_restarts(
    urls: dict[str, str], tmp_path: Path
) -> None:
    """Enough cache misses exhaust the JVM; cleanup starts from a fresh pod."""
    [pod] = shop_pods("recommendation")
    restarts = pod["status"]["containerStatuses"][0]["restartCount"]

    def crashed() -> bool:
        """Ask for recommendations until the service has restarted."""
        for _ in range(20):
            with contextlib.suppress(urllib.error.HTTPError, TimeoutError):
                http(f"{urls['frontend-proxy']}/api/recommendations?productIds=0PUK6V6EV0")
        [now] = shop_pods("recommendation")
        return bool(now["status"]["containerStatuses"][0]["restartCount"] > restarts)

    during("S07", tmp_path, lambda: eventually(crashed, timeout=120))
    [fresh] = shop_pods("recommendation")
    assert fresh["metadata"]["name"] != pod["metadata"]["name"]


def test_s08_saturates_the_cpu_limit_of_ad(urls: dict[str, str], tmp_path: Path) -> None:
    """ad uses its whole CPU limit of one core."""
    cpu = 'sum(rate(container_cpu_usage_seconds_total{namespace="shop",container="ad"}[1m]))'

    def busy() -> bool:
        """Whether ad is near its limit; each request makes it re-read the flag."""
        http(f"{urls['frontend-proxy']}/api/data?contextKeys=telescopes")
        return float(prom(urls, cpu)[0]["value"][1]) > 0.8

    assert not busy()
    during("S08", tmp_path, lambda: eventually(busy, timeout=150))
    assert eventually(lambda: not busy(), timeout=150)


def container(service: str) -> dict[str, Any]:
    """Status of the main container of a service with one pod."""
    [pod] = shop_pods(service)
    [status] = [c for c in pod["status"]["containerStatuses"] if c["name"] == service]
    return dict(status)


@pytest.mark.parametrize(
    ("scenario", "service", "reason"),
    [("S02", "product-catalog", ""), ("S03", "checkout", "OOMKilled")],
)
def test_repeated_crashes_stop_orders(
    scenario: str, service: str, reason: str, urls: dict[str, str], tmp_path: Path
) -> None:
    """The container keeps crashing and orders fail; cleanup starts from a fresh pod."""
    crashes = container(service)["restartCount"]

    def crashing() -> bool:
        """Whether it crashed twice, at least once for the expected reason."""
        status = container(service)
        reasons.add(json.dumps([status["state"], status["lastState"]]))
        return bool(status["restartCount"] >= crashes + 2) and any(reason in r for r in reasons)

    reasons: set[str] = set()

    def observe() -> None:
        """Kubernetes shows the crashes, and customers notice."""
        assert eventually(crashing, timeout=120)
        assert eventually(lambda: not order_works(urls))

    during(scenario, tmp_path, observe)
    assert container(service)["restartCount"] == 0
    assert eventually(lambda: order_works(urls))


def test_s04_saturates_the_cpu_limit_of_recommendation(
    urls: dict[str, str], tmp_path: Path
) -> None:
    """recommendation uses its whole CPU limit of one core."""
    name = 'namespace="shop",container="recommendation"'
    cpu = f"sum(rate(container_cpu_usage_seconds_total{{{name}}}[1m]))"

    def busy() -> bool:
        """Whether it is near its limit."""
        return float(prom(urls, cpu)[0]["value"][1]) > 0.8

    # After S02, its gRPC client keeps a thread busy for a minute or two.
    assert eventually(lambda: not busy(), timeout=240)
    during("S04", tmp_path, lambda: eventually(busy, timeout=150))
    assert eventually(lambda: not busy(), timeout=150)


@pytest.mark.parametrize("scenario", ["S09", "S10"])
def test_lost_dependency_stops_orders(scenario: str, urls: dict[str, str], tmp_path: Path) -> None:
    """checkout cannot reach payment (S09), or shipping cannot resolve quote (S10)."""
    assert order_works(urls)

    def observe() -> None:
        """No order gets through."""
        assert not any(order_works(urls) for _ in range(3))

    during(scenario, tmp_path, observe)
    assert eventually(lambda: order_works(urls))
