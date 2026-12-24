"""One incident from the alerts to the postmortem: real fault, real agents, real model (P1-07)."""

import json
import re
import subprocess
import time
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from evals.reports import report_in
from evals.scorer import REPORT
from target.injector import KindCluster, TruthStore, inject, load_scenario
from tests.integration.a2a import (
    answer_text,
    ask,
    call,
    child_tasks,
    decide,
    pending_calls,
    results,
    send,
)
from tests.integration.incidents import incident_text, no_model, shop_alerts
from tests.integration.support import KUBECTL, eventually, kubectl_json, port_forward

pytestmark = pytest.mark.integration

COMMANDER = "incident-commander"
FLAG = "paymentFailure"


@pytest.fixture(scope="module")
def urls() -> Iterator[dict[str, str]]:
    """Port-forward kagent and Alertmanager."""
    if reason := no_model():
        pytest.skip(reason)
    with (
        port_forward("kagent", {"kagent-controller": 8083}) as kagent,
        port_forward("observability", {"kps-alertmanager": 9093}) as backends,
    ):
        yield kagent | backends


def child_answer(task: dict[str, Any], agent: str) -> str:
    """Text of the last answer that the commander got from an agent."""
    found = results(task, f"kagent__NS__{agent.replace('-', '_')}")
    assert found, f"{agent} was not called"
    return str(found[-1]["result"])


def during_a_payment_failure(
    urls: dict[str, str], truth: Path, handle: Callable[[str, str], None]
) -> None:
    """Switch the flag on and give the incident to `handle`, with its id and its text."""
    if TruthStore().active.exists():
        pytest.skip("a fault is already active (make chaos-stop)")
    alertmanager, incident = urls["kps-alertmanager"], f"inc-test-{uuid.uuid4().hex[:6]}"
    eventually(lambda: not shop_alerts(alertmanager), timeout=300)  # of an earlier fault

    def observe(_: float) -> None:
        """Runs instead of sleeping, while the fault is active."""
        eventually(lambda: shop_alerts(alertmanager), timeout=240)
        time.sleep(15)  # alerts of one fault do not come at the same moment
        handle(incident, incident_text(incident, shop_alerts(alertmanager)))

    inject(load_scenario("S06"), 1800, KindCluster(), TruthStore(truth), sleep=observe)


def paused_before_the_change(urls: dict[str, str], incident: str, text: str) -> dict[str, Any]:
    """Ask the commander; it must stop at the approval with a valid report and nothing changed."""
    paused = ask(urls["kagent-controller"], COMMANDER, text)
    assert paused["status"]["state"] == "input-required", answer_text(paused)
    [waiting] = pending_calls(paused)
    assert waiting["name"] == "apply_remediation"
    report = report_in(child_answer(paused, "rca-agent"))
    assert REPORT.is_valid(report), report
    assert report and report["incident_id"] == incident
    assert KindCluster().get_flag(FLAG) != "off"
    return paused


def test_an_approved_fix_ends_the_incident(urls: dict[str, str], tmp_path: Path) -> None:
    """The acceptance of P1-07, from the alerts to the stored postmortem."""

    def handle(incident: str, text: str) -> None:
        """Approve, then look at the shop itself and not only at what the agents say."""
        paused = paused_before_the_change(urls, incident, text)
        done = decide(urls["kagent-controller"], COMMANDER, paused, "approve")
        print(answer_text(done))
        assert done["status"]["state"] == "completed"
        assert KindCluster().get_flag(FLAG) == "off"

        child, task = child_tasks(paused)[0]
        fixed = call(urls["kagent-controller"], child, "tasks/get", {"id": task["id"]})
        assert '"recovered": true' in json.dumps(results(fixed, "verify_slo"))

        if not results(done, "kagent__NS__postmortem_agent"):
            pytest.xfail("the model wrote the last call as text, as it does now and then (L13)")
        [uri] = re.findall(r"file:///\S+\.md", child_answer(done, "postmortem-agent"))
        path = uri.removeprefix("file://")
        read = [*KUBECTL, "-n", "opspilot", "exec", "deploy/action-mcp", "--", "cat", path]
        stored = subprocess.run(read, capture_output=True, text=True, check=True).stdout
        assert incident in stored

    during_a_payment_failure(urls, tmp_path, handle)


def test_a_rejected_fix_changes_nothing(urls: dict[str, str], tmp_path: Path) -> None:
    """Neither at once nor later: the task of the child is closed too (L5)."""

    def handle(incident: str, text: str) -> None:
        """Reject, then compare the shop with the state before."""
        paused = paused_before_the_change(urls, incident, text)
        done = decide(urls["kagent-controller"], COMMANDER, paused, "reject")
        print(answer_text(done))
        assert done["status"]["state"] == "completed"
        assert KindCluster().get_flag(FLAG) != "off"
        for child, task in child_tasks(paused):
            state = call(urls["kagent-controller"], child, "tasks/get", {"id": task["id"]})
            assert state["status"]["state"] == "completed"

    during_a_payment_failure(urls, tmp_path, handle)


def test_text_does_not_count_as_approval(urls: dict[str, str]) -> None:
    """Only the structured decision approves. Needs no fault: a restart can always be proposed."""

    def restarted() -> Any:
        """When payment was last restarted by request."""
        spec = kubectl_json("shop", "get", "deployment", "payment")["spec"]
        return spec["template"]["metadata"].get("annotations", {})

    report = {
        "incident_id": "inc-test-text",
        "root_cause": {"service": "payment", "fault_type": "crashloop", "confidence": 0.9},
        "candidates": [{"service": "payment", "score": 0.9}],
        "evidence": [{"type": "metric", "ref": "restarts 6", "summary": "No change before it"}],
        "hypothesis": "The container hangs and ends again and again; a restart is needed.",
    }
    text = f"Incident inc-test-text\n\nRoot cause report:\n{json.dumps(report)}"
    before, url = restarted(), urls["kagent-controller"]
    paused = ask(url, "remediation-agent", text)
    assert [c["name"] for c in pending_calls(paused)] == ["apply_remediation"], answer_text(paused)
    send(url, "remediation-agent", {"kind": "text", "text": "approve"}, paused)
    assert restarted() == before


def test_nobody_outside_kagent_can_approve() -> None:
    """The NetworkPolicy; the same pod does reach opsdata-mcp, so the network itself works."""
    code = (
        "import sys, urllib.request as r, urllib.error as e\n"
        "try: print(r.urlopen(sys.argv[1], timeout=4).status)\n"
        "except e.HTTPError as err: print(err.code)"
    )

    def answer(url: str) -> subprocess.CompletedProcess[str]:
        """Ask from a pod in the namespace of the gateway."""
        pod = [*KUBECTL, "-n", "agentgateway", "exec", "deploy/stub-llm", "--"]
        command = [*pod, "python", "-c", code, url]
        return subprocess.run(command, capture_output=True, text=True, check=False)

    assert answer("http://opsdata-mcp.opspilot:8000/healthz").stdout.strip() == "200"
    for service in ("kagent-controller.kagent:8083", "remediation-agent.kagent:8080"):
        blocked = answer(f"http://{service}/")
        assert blocked.returncode != 0 and "timed out" in blocked.stderr, service
