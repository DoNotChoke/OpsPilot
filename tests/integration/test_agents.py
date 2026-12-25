"""The agents on the real cluster: a real fault, its real alerts, the real model."""

import json
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from evals.reports import report_in
from evals.scorer import REPORT
from target.injector import KindCluster, TruthStore, inject, load_scenario
from tests.integration.a2a import answer_text, ask
from tests.integration.incidents import incident_text, no_model, shop_alerts
from tests.integration.support import eventually, kubectl_json, port_forward

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("no_commander")]

INCIDENT = "inc-test-agents"
TRIES, ENOUGH = 10, 8  # tasks/phase-1-todo.md, T28


@pytest.fixture(scope="module")
def urls() -> Iterator[dict[str, str]]:
    """Port-forward kagent and Alertmanager."""
    with (
        port_forward("kagent", {"kagent-controller": 8083}) as kagent,
        port_forward("observability", {"kps-alertmanager": 9093}) as backends,
    ):
        yield kagent | backends


@pytest.fixture(scope="module")
def model() -> None:
    """Skip with a message if there is no model."""
    if reason := no_model():
        pytest.skip(reason)


def test_rca_agent_reports_a_payment_failure(
    urls: dict[str, str], model: None, tmp_path: Path
) -> None:
    """S06: valid reports for this incident. What the right answer is, only the scorer knows."""
    if TruthStore().active.exists():
        pytest.skip("a fault is already active (make chaos-stop)")
    eventually(
        lambda: not shop_alerts(urls["kps-alertmanager"]), timeout=300
    )  # those of an earlier fault
    reports: list[Any] = []

    def observe(_: float) -> None:
        """Runs instead of sleeping, while the fault is active."""
        eventually(lambda: shop_alerts(urls["kps-alertmanager"]), timeout=240)
        time.sleep(15)  # alerts of one fault do not come at the same moment
        text = incident_text(INCIDENT, shop_alerts(urls["kps-alertmanager"]))
        with ThreadPoolExecutor(3) as pool:
            tasks = pool.map(
                lambda _: ask(urls["kagent-controller"], "rca-agent", text), range(TRIES)
            )
            reports.extend(report_in(answer_text(task)) for task in tasks)

    fault = load_scenario("S06")
    inject(fault, 900, KindCluster(), TruthStore(tmp_path), sleep=observe)
    valid = [r for r in reports if r and REPORT.is_valid(r) and r["incident_id"] == INCIDENT]
    right = [r for r in valid if r["root_cause"]["service"] == fault.target_service]
    print(f"{len(valid)} of {TRIES} valid, {len(right)} name the right service")
    assert len(valid) >= ENOUGH, reports


def test_the_tools_of_the_agents_do_not_show_the_chaos_tool(urls: dict[str, str]) -> None:
    """Asked directly, with the same tools server; the stub model does what the prompt says."""

    def tool(**args: str | bool) -> str:
        """What the tool returns to an agent."""
        prompt = f"CALL k8s_get_resources {json.dumps(args)}"
        return answer_text(ask(urls["kagent-controller"], "stub-smoke", prompt))

    assert "checkout-" in tool(resource_type="pods", namespace="shop")  # so the calls are right
    for resource in ("pods", "configmaps", "networkchaos.chaos-mesh.org"):
        assert "failed: exit status 1" in tool(resource_type=resource, namespace="chaos-mesh")
    assert "failed: exit status 1" in tool(resource_type="pods", all_namespaces=True)


@pytest.mark.parametrize("namespace", ["kagent", "opspilot", "agentgateway"])
def test_no_pod_behind_the_agents_sees_the_host(namespace: str) -> None:
    """Truth is a file on the Mac; without hostPath no agent, tool or gateway can read it."""
    pods = kubectl_json(namespace, "get", "pods")["items"]
    assert pods
    volumes = [volume for pod in pods for volume in pod["spec"].get("volumes", [])]
    assert [v["name"] for v in volumes if "hostPath" in v] == []
    assert [v["name"] for v in volumes if "truth" in json.dumps(v).lower()] == []
