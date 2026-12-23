"""action-mcp on the real cluster: real dry runs, a real store and real permissions."""

import json
import subprocess
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import psycopg
import pytest
from jsonschema import Draft202012Validator
from mcp import Client

from services.action_mcp.allowlist import DEPLOYMENTS
from services.action_mcp.changes import Plan
from services.action_mcp.proposals import PostgresProposals, Proposal
from target.injector import with_variant
from tests.action_shop import action
from tests.integration.support import KUBECTL, eventually, kubectl_json, port_forward

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[2]
SCHEMA = json.loads((ROOT / "contracts/proposal_result.schema.json").read_text())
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
    decode = subprocess.run(["base64", "-d"], input=secret, capture_output=True, text=True)
    with port_forward("postgres", {"postgres": 5432}) as urls:
        address = urls["postgres"].removeprefix("http://")
        url = decode.stdout.replace("postgres.postgres:5432", address)
        yield url
        with psycopg.connect(url) as db:
            db.execute("DELETE FROM proposals WHERE incident_id = %s", [INCIDENT])


async def propose(server: str, asked: dict[str, Any]) -> Any:
    """Call the tool and check its answer against the contract."""
    async with Client(server) as client:
        arguments = {"incident_id": INCIDENT, "action": asked}
        result = await client.call_tool("propose_remediation", arguments)
    assert not result.is_error, result.content
    Draft202012Validator(SCHEMA).validate(result.structured_content)
    return result.structured_content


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
        stored = await PostgresProposals(database).find(answer["proposal_id"])
        assert stored is not None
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


async def test_a_proposal_expires(database: str) -> None:
    """By the clock of the database: 15 minutes, then it cannot be found."""
    plan = Plan(path="/x", patch=[], risk="low", diff="-a: 1")
    for lifetime, found in ((timedelta(minutes=15), True), (timedelta(0), False)):
        store = PostgresProposals(database, lifetime)
        proposal = Proposal(incident_id=INCIDENT, action={"kind": "restart"}, plan=plan)
        await store.save(proposal)
        assert (await store.find(proposal.id) == proposal) is found
    assert await store.find("prop-unknown") is None
    with psycopg.connect(database) as db:
        row = db.execute(
            "SELECT max(expires_at - created_at) FROM proposals WHERE incident_id = %s", [INCIDENT]
        ).fetchone()
    assert row == (timedelta(minutes=15),)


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
        command = [*KUBECTL, "-n", "opspilot", "logs", "deploy/action-mcp", "--since=5m"]
        logs = subprocess.run(command, capture_output=True, text=True, check=True).stdout
        lines = [json.loads(line) for line in logs.splitlines() if line.startswith("{")]
        return [x for x in lines if x["logger"] == "audit" and x["incident_id"] == INCIDENT]

    lines = eventually(found, timeout=20)
    assert {"proposed", "refused"} <= {line["outcome"] for line in lines}
    assert all(line["trace_id"] and line["action"]["kind"] for line in lines)
