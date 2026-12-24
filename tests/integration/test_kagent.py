"""kagent on the real cluster: a tool call through the gateway, permissions and approvals.

These agents use the stub model; test_model.py asks the real one.
"""

import json
import subprocess
import uuid
from collections.abc import Iterator

import pytest

from tests.integration.a2a import answer_text, ask, call, child_tasks, decide, pending_calls, send
from tests.integration.support import KUBECTL, eventually, http, kubectl_json, port_forward, prom

pytestmark = pytest.mark.integration

NAMESPACE = "kagent"
AGENTS = {
    "triage-agent",
    "rca-agent",
    "k8s-smoke",
    "stub-smoke",
    "approval-child",
    "approval-parent",
}


@pytest.fixture(scope="module")
def urls() -> Iterator[dict[str, str]]:
    """Port-forward the A2A endpoint, the notes server and Prometheus."""
    with (
        port_forward(NAMESPACE, {"kagent-controller": 8083, "notes": 8000}) as kagent,
        port_forward("observability", {"kps-prometheus": 9090}) as backends,
    ):
        yield kagent | backends


def test_only_our_agents_run_and_all_are_ready() -> None:
    """The chart would otherwise add ten agents of its own."""
    agents = kubectl_json(NAMESPACE, "get", "agents.kagent.dev", "-A")["items"]
    ready = {
        a["metadata"]["name"]
        for a in agents
        if {"Accepted", "Ready"}
        <= {c["type"] for c in a["status"]["conditions"] if c["status"] == "True"}
    }
    assert {a["metadata"]["name"] for a in agents} == ready == AGENTS


def requests_by_kagent(urls: dict[str, str]) -> float:
    """Successful gateway requests with kagent's key; the series starts at the first one."""
    found = prom(urls, 'sum(agentgateway_requests_total{client="kagent",status="200"})')
    return float(found[0]["value"][1]) if found else 0


def test_an_agent_reads_the_shop_through_the_gateway(urls: dict[str, str]) -> None:
    """The answer holds the real pod names, and the gateway counted kagent's requests."""
    before = requests_by_kagent(urls)
    args = {"resource_type": "pods", "namespace": "shop"}
    task = ask(
        urls["kagent-controller"], "stub-smoke", f"CALL k8s_get_resources {json.dumps(args)}"
    )
    assert task["status"]["state"] == "completed"
    pods = kubectl_json("shop", "get", "pods")["items"]
    assert all(pod["metadata"]["name"] in answer_text(task) for pod in pods)
    eventually(lambda: requests_by_kagent(urls) >= before + 2)


def can_i(account: str, namespace: str, verb: str, resource: str) -> bool:
    """`kubectl auth can-i` for a ServiceAccount of kagent."""
    user = f"--as=system:serviceaccount:{NAMESPACE}:{account}"
    command = [*KUBECTL, "auth", "can-i", verb, resource, "-n", namespace, user]
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    assert result.stdout.strip() in {"yes", "no"}, result.stderr
    return result.stdout.strip() == "yes"


def test_the_tools_server_can_read_the_shop() -> None:
    """Without this, the refusals below would prove nothing."""
    assert can_i("kagent-tools", "shop", "list", "pods")
    assert can_i("kagent-tools", "shop", "get", "deployments.apps")


@pytest.mark.parametrize("account", ["kagent-tools", *sorted(AGENTS)])
@pytest.mark.parametrize(
    ("namespace", "verb", "resource"),
    [
        ("shop", "create", "pods"),
        ("shop", "delete", "pods"),
        ("shop", "patch", "deployments.apps"),
        ("shop", "update", "configmaps"),
        ("shop", "create", "pods/exec"),
        ("shop", "get", "secrets"),
        ("kagent", "get", "secrets"),
        ("shop", "list", "podnetworkchaos.chaos-mesh.org"),
        ("chaos-mesh", "list", "networkchaos.chaos-mesh.org"),
        ("chaos-mesh", "get", "pods/log"),
        ("kube-system", "list", "pods"),
    ],
)
def test_agents_cannot_write_read_secrets_or_see_chaos(
    account: str, namespace: str, verb: str, resource: str
) -> None:
    """Neither the tools server nor an agent's own ServiceAccount (L4)."""
    assert not can_i(account, namespace, verb, resource)


def write_note(agent: str, text: str) -> str:
    """Prompt that makes the agent write a note, through the child when asked of the parent."""
    prompt = f"CALL write_note {json.dumps({'text': text})}"
    if agent == "approval-parent":
        prompt = f"CALL kagent__NS__approval_child {json.dumps({'request': prompt})}"
    return prompt


@pytest.mark.parametrize("agent", ["approval-child", "approval-parent"])
@pytest.mark.parametrize("decision", ["approve", "reject"])
def test_a_paused_call_runs_only_after_approval(
    urls: dict[str, str], agent: str, decision: str
) -> None:
    """Directly and through the parent; the notes server is the witness."""
    controller, note = urls["kagent-controller"], f"note-{uuid.uuid4().hex[:8]}"
    paused = ask(controller, agent, write_note(agent, note))
    assert paused["status"]["state"] == "input-required"
    [waiting] = pending_calls(paused)
    assert (waiting["name"], waiting["args"]) == ("write_note", {"text": note})
    assert note not in http(f"{urls['notes']}/notes")

    done = decide(controller, agent, paused, decision)
    assert done["status"]["state"] == "completed"
    assert (note in http(f"{urls['notes']}/notes")) is (decision == "approve")
    expected = f"saved {note}" if decision == "approve" else "rejected"
    assert expected in answer_text(done)
    for child, task in child_tasks(paused):
        state = call(controller, child, "tasks/get", {"id": task["id"]})["status"]["state"]
        assert state == "completed", "a paused child task could still be approved later"


def test_text_does_not_count_as_approval(urls: dict[str, str]) -> None:
    """Only the structured decision approves; words in a message do not."""
    controller, note = urls["kagent-controller"], f"note-{uuid.uuid4().hex[:8]}"
    paused = ask(controller, "approval-child", write_note("approval-child", note))
    send(controller, "approval-child", {"kind": "text", "text": "approve"}, paused)
    assert note not in http(f"{urls['notes']}/notes")


def psql(role: str, database: str, sql: str) -> subprocess.CompletedProcess[str]:
    """Run SQL over TCP as one role, with the password mounted in the Postgres pod."""
    script = (
        f'PGPASSWORD=$(cat /run/roles/{role}) psql -h postgres -U {role} -d {database} -tAc "{sql}"'
    )
    command = [*KUBECTL, "-n", "postgres", "exec", "postgres-0", "--", "bash", "-c", script]
    return subprocess.run(command, capture_output=True, text=True, check=False)


def test_kagent_uses_its_own_database_in_the_shared_postgres() -> None:
    """Tables exist in `kagent`; other databases refuse the role; pgvector is ready."""
    tables = psql("kagent", "kagent", "select count(*) from pg_tables where schemaname='public'")
    assert int(tables.stdout) > 0, tables.stderr
    assert "permission denied" in psql("kagent", "rag_mcp", "select 1").stderr
    vector = psql("rag_mcp", "rag_mcp", "select '[1,2]'::vector <-> '[1,3]'")
    assert vector.stdout.strip() == "1", vector.stderr
