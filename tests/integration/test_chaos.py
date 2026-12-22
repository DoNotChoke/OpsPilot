"""S01 on the real cluster: the fault is visible in metrics, hidden from agents, and cleaned up."""

import json
import subprocess
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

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

    leaked = [
        event["message"]
        for event in kubectl_json("shop", "get", "events")["items"]
        if "chaos" in json.dumps(event["involvedObject"])
        and datetime.fromisoformat(event["lastTimestamp"]) >= began.replace(microsecond=0)
    ]
    assert leaked == []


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
