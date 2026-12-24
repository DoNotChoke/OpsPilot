"""agents/tools: how agents reach the MCP servers, and who reaches the agents."""

from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
DOCS = [
    doc
    for path in sorted((ROOT / "agents/tools").glob("*.yaml"))
    for doc in yaml.safe_load_all(path.read_text())
]
SERVERS: dict[str, dict[str, Any]] = {
    d["metadata"]["name"]: d["spec"] for d in DOCS if d["kind"] == "RemoteMCPServer"
}


def secret_of(server: str) -> str:
    """The Secret with the gateway key that a server is called with."""
    [header] = SERVERS[server]["headersFrom"]
    assert (header["name"], header["valueFrom"]["key"]) == ("Authorization", "authorization")
    name: str = header["valueFrom"]["name"]
    return name


def test_all_tools_are_called_through_the_gateway() -> None:
    """It checks the key, limits, traces, and refuses apply_remediation to others."""
    for name, spec in SERVERS.items():
        assert spec["url"].startswith("http://gateway.agentgateway:8080/mcp/"), name


def test_only_the_server_for_remediation_uses_the_key_that_may_apply() -> None:
    """ADR 0006: the gateway shows apply_remediation to that client only."""
    keys = {name: secret_of(name) for name in SERVERS}
    assert keys.pop("remediation") == "remediation-key"
    assert set(keys.values()) == {"kagent-model"}


def test_the_server_for_remediation_waits_longer_than_verify_slo() -> None:
    """verify_slo takes up to 10 minutes; kagent gives up after 30 seconds by default."""
    spec = SERVERS["remediation"]
    assert (spec["timeout"], spec["sseReadTimeout"]) == ("11m", "11m")


def test_only_the_namespace_itself_reaches_agents_and_controller() -> None:
    """kagent does not check who approves a call, so nobody else may get there (L6)."""
    [policy] = [d for d in DOCS if d["kind"] == "NetworkPolicy"]
    assert policy["metadata"]["namespace"] == "kagent"
    assert policy["spec"] == {
        "podSelector": {},
        "policyTypes": ["Ingress"],
        "ingress": [{"from": [{"podSelector": {}}]}],
    }
