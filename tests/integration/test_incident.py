"""One incident from the alerts to the postmortem: real fault, agents and model (P1-07, P1-09)."""

import json
import re
import subprocess
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from evals.reports import report_in
from evals.scorer import REPORT
from services.alert_bridge.store import OPEN_FOR, WINDOW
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
from tests.integration.incidents import end_silences, no_model, shop_alerts
from tests.integration.support import KUBECTL, eventually, http, kubectl_json, port_forward

pytestmark = pytest.mark.integration

COMMANDER = "incident-commander"
FLAG = "paymentFailure"
UI_USER = "admin@kagent.dev"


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


def incidents() -> list[dict[str, Any]]:
    """What alert-bridge knows. Its pod is restarted in these tests, so connect each time."""
    with port_forward("opspilot", {"alert-bridge": 8000}) as urls:
        found: list[dict[str, Any]] = http(f"{urls['alert-bridge']}/incidents")
    return found


def quiet() -> bool:
    """Whether a new alert would open a new incident."""
    now = datetime.now(UTC)
    for incident in incidents():
        if now - datetime.fromisoformat(incident["opened_at"]) < OPEN_FOR:
            ends = [alert["ends_at"] for alert in incident["alerts"]]
            if None in ends or now - max(map(datetime.fromisoformat, ends)) < WINDOW:
                return False
    return True


def sessions(kagent: str) -> set[str]:
    """The commander's sessions that the kagent UI lists."""
    url = f"{kagent}/api/sessions/agent/kagent/{COMMANDER}"
    return {found["id"] for found in http(url, headers={"X-User-Id": UI_USER})["data"] or []}


def restart_bridge() -> None:
    """Kill the pod and wait for the next one."""
    command = [*KUBECTL, "-n", "opspilot"]
    label = "app.kubernetes.io/name=alert-bridge"
    subprocess.run([*command, "delete", "pod", "-l", label], check=True, capture_output=True)
    wait = ["rollout", "status", "deploy/alert-bridge", "--timeout=60s"]
    subprocess.run([*command, *wait], check=True, capture_output=True)


def during_a_payment_failure(
    urls: dict[str, str], truth: Path, handle: Callable[[str, dict[str, Any]], None]
) -> None:
    """Switch the flag on and wait until the commander, started by the alerts, asks for approval.

    alert-bridge is killed while it collects alerts, and again when the task exists.
    """
    if TruthStore().active.exists():
        pytest.skip("a fault is already active (make chaos-stop)")
    kagent = urls["kagent-controller"]
    eventually(lambda: not shop_alerts(urls["kps-alertmanager"]), timeout=300)
    eventually(quiet, timeout=300)
    end_silences(urls["kps-alertmanager"])  # of other tests
    before, sessions_before = {found["id"] for found in incidents()}, sessions(kagent)

    def new() -> list[dict[str, Any]]:
        """Incidents of this fault."""
        return [found for found in incidents() if found["id"] not in before]

    def observe(_: float) -> None:
        """Runs instead of sleeping, while the fault is active."""
        eventually(new, timeout=240)
        restart_bridge()
        eventually(lambda: new()[0]["task_id"], timeout=240)
        restart_bridge()
        eventually(lambda: new()[0]["state"] not in ("sending", "investigating"), timeout=300)
        [incident] = new()
        assert incident["state"] == "paused"
        params = {"id": incident["task_id"]}
        handle(incident["id"], call(kagent, COMMANDER, "tasks/get", params, UI_USER))

    inject(load_scenario("S06"), 1800, KindCluster(), TruthStore(truth), sleep=observe)
    [incident] = new()
    assert sessions(kagent) - sessions_before == {incident["context_id"]}


def check_before_the_change(paused: dict[str, Any], incident: str) -> None:
    """The commander stopped at the approval, with a valid report and nothing changed."""
    assert paused["status"]["state"] == "input-required", answer_text(paused)
    [waiting] = pending_calls(paused)
    assert waiting["name"] == "apply_remediation"
    report = report_in(child_answer(paused, "rca-agent"))
    assert REPORT.is_valid(report), report
    assert report and report["incident_id"] == incident
    assert KindCluster().get_flag(FLAG) != "off"


def test_an_approved_fix_ends_the_incident(urls: dict[str, str], tmp_path: Path) -> None:
    """The acceptance of P1-07, from the alerts to the stored postmortem."""

    def handle(incident: str, paused: dict[str, Any]) -> None:
        """Approve, then look at the shop itself and not only at what the agents say."""
        check_before_the_change(paused, incident)
        done = decide(urls["kagent-controller"], COMMANDER, paused, "approve", UI_USER)
        print(answer_text(done))
        assert done["status"]["state"] == "completed"
        assert KindCluster().get_flag(FLAG) == "off"

        child, task = child_tasks(paused)[0]
        fixed = call(urls["kagent-controller"], child, "tasks/get", {"id": task["id"]}, UI_USER)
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

    def handle(incident: str, paused: dict[str, Any]) -> None:
        """Reject, then compare the shop with the state before."""
        check_before_the_change(paused, incident)
        done = decide(urls["kagent-controller"], COMMANDER, paused, "reject", UI_USER)
        print(answer_text(done))
        assert done["status"]["state"] == "completed"
        assert KindCluster().get_flag(FLAG) != "off"
        for child, task in child_tasks(paused):
            state = call(urls["kagent-controller"], child, "tasks/get", {"id": task["id"]}, UI_USER)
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
