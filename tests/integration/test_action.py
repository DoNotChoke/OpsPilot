"""action-mcp on the real cluster: real changes, a real store and real permissions."""

import asyncio
import base64
import json
import subprocess
import time
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx2
import psycopg
import pytest
from jsonschema import Draft202012Validator
from mcp import Client, MCPError
from mcp.client.streamable_http import streamable_http_client

from services.action_mcp.allowlist import DEPLOYMENTS, NotAllowedError
from services.action_mcp.changes import Plan
from services.action_mcp.store import PostgresStore, Proposal
from target.injector import KindCluster, TruthStore, inject, load_scenario, with_variant
from tests.action_shop import action
from tests.integration.support import (
    KUBECTL,
    eventually,
    gateway_key,
    kubectl_json,
    port_forward,
)

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("no_commander")]

ROOT = Path(__file__).resolve().parents[2]
CONTRACTS = {
    "propose_remediation": "proposal_result",
    "apply_remediation": "apply_result",
    "verify_slo": "slo_result",
    "get_incident_timeline": "incident_timeline",
    "write_postmortem": "postmortem_result",
}
ACCOUNT = "system:serviceaccount:opspilot:action-mcp"
INCIDENT = "test-action"
FLAG = "imageSlowLoad"  # has no effect without a real browser


@pytest.fixture(scope="module")
def server() -> Iterator[str]:
    """The MCP endpoint of the running server."""
    with port_forward("opspilot", {"action-mcp": 8000}) as urls:
        yield f"{urls['action-mcp']}/mcp"


@pytest.fixture(scope="module")
def database() -> Iterator[str]:
    """The server's own database; the rows of these tests are removed at the end."""
    secret = kubectl_json("opspilot", "get", "secret", "action-mcp-database")["data"]["url"]
    with port_forward("postgres", {"postgres": 5432}) as urls:
        address = urls["postgres"].removeprefix("http://")
        url = base64.b64decode(secret).decode().replace("postgres.postgres:5432", address)
        yield url
        with psycopg.connect(url) as db:
            db.execute("DELETE FROM proposals WHERE incident_id = %s", [INCIDENT])
            db.execute("DELETE FROM events WHERE incident_id = %s", [INCIDENT])


@pytest.fixture(scope="module")
def gateway() -> Iterator[str]:
    """The tools as agents reach them."""
    with port_forward("agentgateway", {"gateway": 8080}) as urls:
        yield f"{urls['gateway']}/mcp/action"


async def request(url: str, tool: str, key: str = "", **arguments: Any) -> Any:
    """Call a tool; verify_slo can take minutes."""
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    async with (
        httpx2.AsyncClient(headers=headers, timeout=400) as web,
        Client(streamable_http_client(url, http_client=web)) as client,
    ):
        return await client.call_tool(tool, arguments)


async def use(url: str, tool: str, key: str = "", **arguments: Any) -> Any:
    """The answer of a tool, checked against its contract."""
    result = await request(url, tool, key, **arguments)
    assert not result.is_error, result.content
    schema = json.loads((ROOT / f"contracts/{CONTRACTS[tool]}.schema.json").read_text())
    Draft202012Validator(schema).validate(result.structured_content)
    return result.structured_content


async def propose(server: str, asked: dict[str, Any], key: str = "") -> Any:
    """Call propose_remediation."""
    return await use(server, "propose_remediation", key, incident_id=INCIDENT, action=asked)


def state() -> dict[str, Any]:
    """What a change to the shop would alter; status updates do not count."""
    items = kubectl_json("shop", "get", "deployments,replicasets,configmaps")["items"]
    return {
        f"{item['kind']}/{item['metadata']['name']}": (
            item["metadata"].get("generation") or item["metadata"]["resourceVersion"],
            item.get("spec"),
            item.get("data"),
        )
        for item in items
    }


def set_flag(variant: str) -> None:
    """Switch the harmless flag."""
    text = kubectl_json("shop", "get", "configmap", "flagd-config")["data"]["demo.flagd.json"]
    patch = json.dumps({"data": {"demo.flagd.json": with_variant(text, FLAG, variant)}})
    command = [*KUBECTL, "-n", "shop", "patch", "configmap", "flagd-config", "--type=merge", "-p"]
    subprocess.run([*command, patch], check=True, capture_output=True)


@pytest.fixture
def flag_on() -> Iterator[None]:
    """A flag that can be turned off."""
    set_flag("5sec")
    yield
    set_flag("off")


async def test_every_kind_is_dry_run_and_nothing_changes(
    server: str, database: str, flag_on: None
) -> None:
    """The diff comes from Kubernetes, the proposal is stored, and the shop stays as it is."""
    path = f"data.demo.flagd.json.flags.{FLAG}.defaultVariant"
    expected = {
        "scale": (action("scale", "currency", replicas=2), "+spec.replicas: 2"),
        "restart": (action("restart", "currency"), "kubectl.kubernetes.io/restartedAt"),
        "rollback": (action("rollback", "currency"), "containers[currency].image"),
        "toggle_flag": (
            action("toggle_flag", "flagd-config", flag=FLAG, value="off"),
            f'-{path}: "5sec"\n+{path}: "off"',
        ),
    }
    before = state()
    for kind, (asked, diff) in expected.items():
        answer = await propose(server, asked)
        if kind == "rollback" and "no older version" in answer["reason"]:
            pytest.skip("currency has one version; run `make chaos SCENARIO=S05` once")
        assert answer["allowed"], answer
        assert diff in answer["dry_run_diff"]
        stored = await PostgresStore(database).claim(answer["proposal_id"])
        assert (stored.incident_id, stored.action) == (INCIDENT, asked)
        assert stored.plan.diff == answer["dry_run_diff"]
    assert state() == before


async def test_refusals_come_from_the_real_state(server: str) -> None:
    """Unknown flags and other targets, without an error."""
    unknown = action("toggle_flag", "flagd-config", flag="nope", value="off")
    assert "There is no flag 'nope'" in (await propose(server, unknown))["reason"]
    same = action("scale", "currency", replicas=1)
    assert "Nothing would change" in (await propose(server, same))["reason"]
    outside = action("restart", "coredns")
    outside["target"]["namespace"] = "kube-system"
    assert "target.namespace" in (await propose(server, outside))["reason"]


async def test_a_proposal_works_once_and_for_15_minutes(database: str) -> None:
    """By the clock of the database, also when two calls come at the same time."""
    plan = Plan(path="/x", patch=[], risk="low", diff="-a: 1")

    async def stored(lifetime: timedelta) -> str:
        """Id of a new proposal."""
        proposal = Proposal(incident_id=INCIDENT, action={"kind": "restart"}, plan=plan)
        await PostgresStore(database, lifetime).save(proposal)
        return proposal.id

    store = PostgresStore(database)
    fresh, late = await stored(timedelta(minutes=15)), await stored(timedelta(0))
    results = await asyncio.gather(*(store.claim(fresh) for _ in range(5)), return_exceptions=True)
    assert sorted(type(result).__name__ for result in results) == [
        *["NotAllowedError"] * 4,
        "Proposal",
    ]
    for proposal_id, reason in ((fresh, "already used"), (late, "expired"), ("x", "no such")):
        with pytest.raises(NotAllowedError, match=reason):
            await store.claim(proposal_id)
    with psycopg.connect(database) as db:
        row = db.execute(
            "SELECT max(expires_at - created_at) FROM proposals WHERE incident_id = %s", [INCIDENT]
        ).fetchone()
    assert row == (timedelta(minutes=15),)


@pytest.mark.parametrize("client", ["kagent", "alert-bridge", "evals", "test"])
async def test_only_the_remediation_agent_reaches_the_apply_tool(gateway: str, client: str) -> None:
    """The others can propose, but neither see nor call apply_remediation."""
    key = gateway_key(client)
    assert (await propose(gateway, action("delete", "currency"), key))["allowed"] is False
    denied = pytest.RaisesExc(MCPError, match="unknown resource")
    with pytest.RaisesGroup(denied, flatten_subgroups=True):  # the client wraps its errors
        await request(gateway, "apply_remediation", key, proposal_id="x")
    headers = {"Authorization": f"Bearer {key}"}
    async with (
        httpx2.AsyncClient(headers=headers) as web,
        Client(streamable_http_client(gateway, http_client=web)) as session,
    ):
        names = {tool.name for tool in (await session.list_tools()).tools}
    assert names == set(CONTRACTS) - {"apply_remediation"}


def test_pods_cannot_go_around_the_gateway() -> None:
    """The NetworkPolicy; the same pod does reach opsdata-mcp, so the network itself works."""
    code = (
        "import sys, urllib.request as r;"
        "print(r.urlopen(f'http://{sys.argv[1]}.opspilot:8000/healthz', timeout=4).status)"
    )

    def status(service: str) -> subprocess.CompletedProcess[str]:
        """Ask a service from a pod next to the gateway."""
        pod = [*KUBECTL, "-n", "agentgateway", "exec", "deploy/stub-llm", "--"]
        command = [*pod, "python", "-c", code]
        return subprocess.run([*command, service], capture_output=True, text=True, check=False)

    assert status("opsdata-mcp").stdout.strip() == "200"
    blocked = status("action-mcp")
    assert blocked.returncode != 0 and "timed out" in blocked.stderr


def payment_fails() -> bool:
    """Whether payment has just refused a charge."""
    command = [*KUBECTL, "-n", "shop", "logs", "deploy/payment", "--since=15s"]
    logs = subprocess.run(command, capture_output=True, text=True, check=True).stdout
    return "fail" in logs.lower()


async def heal(gateway: str, scenario: str, asked: dict[str, Any], directory: Path) -> None:
    """Inject a fault, repair it through the tools with the agent's key, and verify."""
    if TruthStore().active.exists():
        pytest.skip("a fault is already active (make chaos-stop)")
    key = gateway_key("remediation-agent")
    fault = load_scenario(scenario)

    async def repair() -> None:
        """What remediation-agent will do after an approval."""
        where = {"incident_id": INCIDENT, "service": fault.target_service}
        if scenario == "S06":  # payment asks flagd a while later; from then on it must be seen
            await asyncio.to_thread(eventually, payment_fails)
        sick = await use(gateway, "verify_slo", key, **where, wait="1m")
        assert not sick["recovered"], sick
        proposal = await propose(gateway, asked, key)
        assert proposal["allowed"], proposal
        given = {"proposal_id": proposal["proposal_id"]}
        assert (await use(gateway, "apply_remediation", key, **given))["status"] == "applied"
        again = await use(gateway, "apply_remediation", key, **given)
        assert (again["status"], "already used" in again["reason"]) == ("refused", True)
        start = time.monotonic()
        healed = await use(gateway, "verify_slo", key, **where)
        print(f"{scenario}: {sick['problems']} -> {healed} in {time.monotonic() - start:.0f} s")
        assert healed["recovered"], healed

    def instead_of_waiting(_: float) -> None:
        """Runs while the fault is active."""
        asyncio.run(repair())

    await asyncio.to_thread(
        inject, fault, 600, KindCluster(), TruthStore(directory), sleep=instead_of_waiting
    )


async def test_a_bad_deploy_is_rolled_back(gateway: str, database: str, tmp_path: Path) -> None:
    """S05 fails no requests; only the rollout shows it."""
    await heal(gateway, "S05", action("rollback", "currency"), tmp_path)


async def test_a_flag_is_turned_off(gateway: str, database: str, tmp_path: Path) -> None:
    """S06: verify_slo waits until flagd has the change and the errors are gone."""
    asked = action("toggle_flag", "flagd-config", flag="paymentFailure", value="off")
    await heal(gateway, "S06", asked, tmp_path)


async def test_the_timeline_and_the_postmortem_are_kept(server: str, database: str) -> None:
    """The rows come from the tests before; the file is on the volume."""
    timeline = await use(server, "get_incident_timeline", incident_id=INCIDENT)
    outcomes = {event["outcome"] for event in timeline["events"]}
    assert {"proposed", "refused"} <= outcomes
    text = "# Test\n\nWritten by the integration test. Übung 😀\n"
    uri = (await use(server, "write_postmortem", incident_id=INCIDENT, markdown=text))["uri"]
    path = uri.removeprefix("file://")
    pod = [*KUBECTL, "-n", "opspilot", "exec", "deploy/action-mcp", "--"]
    read = subprocess.run([*pod, "cat", path], capture_output=True, text=True, check=True)
    assert read.stdout == text
    subprocess.run([*pod, "rm", path], check=True)


def may(verb: str, resource: str, namespace: str) -> bool:
    """Whether Kubernetes lets the server's account do this."""
    command = [*KUBECTL, "auth", "can-i", verb, resource, "-n", namespace, f"--as={ACCOUNT}"]
    answer = subprocess.run(command, capture_output=True, text=True, check=False).stdout.strip()
    assert answer in ("yes", "no"), answer
    return answer == "yes"


def test_the_account_can_patch_only_what_is_on_the_allowlist() -> None:
    """The second line of defense, whatever the code does."""
    allowed = [f"deployments.apps/{name}" for name in ("currency", DEPLOYMENTS[-1])]
    for resource in [*allowed, "configmaps/flagd-config"]:
        assert may("get", resource, "shop") and may("patch", resource, "shop"), resource
        assert not may("delete", resource, "shop"), resource
        assert not may("get", resource, "kube-system"), resource
    for resource in ("deployments.apps/astronomy-db", "deployments.apps/flagd", "configmaps/x"):
        assert not may("patch", resource, "shop"), resource
    for resource in ("pods", "deployments.apps", "configmaps", "secrets", "namespaces"):
        assert not may("get", resource, "kube-system"), resource
        for verb in ("delete", "deletecollection", "create"):
            assert not may(verb, resource, "shop"), (verb, resource)
    for resource in ("secrets", "pods"):
        assert not may("get", resource, "shop"), resource
    assert not may("create", "pods/exec", "shop")


def test_calls_leave_an_audit_line_with_a_trace() -> None:
    """JSON on stdout, from where Loki can collect it."""

    def found() -> list[dict[str, Any]]:
        """Audit lines of these tests."""
        command = [*KUBECTL, "-n", "opspilot", "logs", "deploy/action-mcp", "--since=20m"]
        logs = subprocess.run(command, capture_output=True, text=True, check=True).stdout
        lines = [json.loads(line) for line in logs.splitlines() if line.startswith("{")]
        return [x for x in lines if x["logger"] == "audit" and x["incident_id"] == INCIDENT]

    lines = eventually(found, timeout=20)
    assert {"proposed", "refused"} <= {line["outcome"] for line in lines}
    assert all(line["trace_id"] and line["audit_id"] for line in lines)
