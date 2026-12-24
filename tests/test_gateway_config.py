"""Checks on gateway/ and the stub model; tests/integration/test_gateway.py has the rest."""

import json
import re
import threading
import urllib.request
from collections.abc import Iterator
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.stub_llm.server import Handler

ROOT = Path(__file__).resolve().parents[1]


def resources(kind: str) -> dict[str, dict[str, Any]]:
    """Gateway objects of one kind, by name."""
    docs = [
        doc
        for path in sorted((ROOT / "gateway/config").glob("*.yaml"))
        for doc in yaml.safe_load_all(path.read_text())
        if doc
    ]
    return {doc["metadata"]["name"]: doc["spec"] for doc in docs if doc["kind"] == kind}


def test_every_route_needs_a_key_and_is_limited_per_client() -> None:
    """Both rules sit on the Gateway, so a new route cannot forget them."""
    policy = resources("AgentgatewayPolicy")["clients"]
    assert [ref["kind"] for ref in policy["targetRefs"]] == ["Gateway"]
    traffic = policy["traffic"]
    assert traffic["apiKeyAuthentication"]["mode"] == "Strict"
    [limit] = traffic["rateLimit"]["local"]
    assert limit["key"] == "apiKey.client"


def test_the_three_entry_points_exist() -> None:
    """ROADMAP P1-02: /v1, /mcp and /a2a."""
    paths = {
        match["path"]["value"]
        for route in resources("HTTPRoute").values()
        for rule in route["rules"]
        for match in rule["matches"]
    }
    tools = {"/mcp", "/mcp/opsdata", "/mcp/action", "/mcp/rag"}
    assert paths == {"/v1", "/stub/v1", *tools, "/a2a", "/a2a/incident-commander"}


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        ("pod 10.244.0.17 refused", "10.244.0.17"),
        ("Authorization: Bearer abc.DEF-123_x", "abc.DEF-123_x"),
        ("key sk-abcdefghijklmnop1234 leaked", "sk-abcdefghijklmnop1234"),
        ("ghp_" + "a1B2" * 9, "a1B2a1B2"),  # built here, or gitleaks takes it for a real token
        ('{"api_key": "' + "abc123" * 2 + '"}', "abc123abc123"),
        ("jwt eyJhbGciOi.eyJzdWIiOiIx.c2lnbmF0dXJl end", "eyJzdWIiOiIx"),
        ("password=hunter2-long", "hunter2-long"),
    ],
)
def test_masking_patterns_catch_secrets(text: str, secret: str) -> None:
    """Built-ins cover email; these patterns cover IPs and tokens."""
    masked = text
    for pattern in masking()["matches"]:
        masked = re.sub(pattern, "<masked>", masked)
    assert secret not in masked


@pytest.mark.parametrize(
    "text",
    [
        "payment p99 is 1.592 s, image demo:3.2.0-payment",
        "trace 4bf92f3577b34da6a3ce929d0e0e4736 span 00f067aa0ba902b7",
        "2026-12-22T09:02:13Z checkout-7648b49844-gdhm5 OOMKilled",
        "tokens: 512, token bucket is empty",
    ],
)
def test_masking_patterns_keep_diagnostic_data(text: str) -> None:
    """Agents need versions, trace IDs, times and pod names."""
    assert [p for p in masking()["matches"] if re.search(p, text)] == []


def masking() -> dict[str, Any]:
    """The regex guard on prompts, the same for the model and for the stub that proves it."""
    policy = resources("AgentgatewayPolicy")["mask-prompts"]
    assert {ref["name"] for ref in policy["targetRefs"]} == {"model", "stub"}
    [guard] = policy["backend"]["ai"]["promptGuard"]["request"]
    assert guard["regex"]["action"] == "Mask"
    assert "Email" in guard["regex"]["builtins"]
    return dict(guard["regex"])


@pytest.fixture
def stub() -> Iterator[str]:
    """The stub model on a free port."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


def test_stub_answers_like_openai_and_remembers_the_request(stub: str) -> None:
    """The gateway needs a valid completion with token usage."""
    body = {"model": "stub", "messages": [{"role": "user", "content": "hi"}]}
    data = json.dumps(body).encode()
    with urllib.request.urlopen(f"{stub}/v1/chat/completions", data=data) as response:
        answer = json.load(response)
    assert answer["choices"][0]["message"]["role"] == "assistant"
    assert answer["usage"]["total_tokens"] > 0
    with urllib.request.urlopen(f"{stub}/last") as response:
        assert json.load(response) == body


def test_only_the_remediation_agent_may_apply() -> None:
    """ADR 0006. The first line lists what others may use; the integration test tries the keys."""
    policy = resources("AgentgatewayPolicy")["action-tools"]
    assert [ref["name"] for ref in policy["targetRefs"]] == ["mcp-action"]
    rule = policy["backend"]["mcp"]["authorization"]
    assert rule["action"] == "Allow"
    others, client = rule["policy"]["matchExpressions"]
    assert client == 'apiKey.client == "remediation-agent"'
    assert others.startswith("mcp.tool.name in [") and "apply" not in others


def test_the_gateway_waits_as_long_as_verify_slo() -> None:
    """The longest wait is 10 minutes; without this rule the gateway gives up after 10 seconds."""
    policy = resources("AgentgatewayPolicy")["action-tools"]
    assert policy["backend"]["http"]["requestTimeout"] == "11m"


def test_only_alert_bridge_may_start_the_commander() -> None:
    """Whoever sends to an agent can also approve. The route shows nothing else of kagent."""
    policy = resources("AgentgatewayPolicy")["a2a-clients"]
    assert [ref["name"] for ref in policy["targetRefs"]] == ["a2a-commander"]
    assert policy["traffic"]["authorization"] == {
        "action": "Allow",
        "policy": {"matchExpressions": ['apiKey.client == "alert-bridge"']},
    }
    [rule] = resources("HTTPRoute")["a2a-commander"]["rules"]
    [rewrite] = rule["filters"]
    path = rewrite["urlRewrite"]["path"]["replacePrefixMatch"]
    assert path == "/api/a2a/kagent/incident-commander"
