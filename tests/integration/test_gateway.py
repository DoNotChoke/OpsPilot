"""The gateway on the real cluster: keys, limits, masking, metrics and traces."""

import base64
import json
import secrets
import urllib.error
import urllib.parse
from collections.abc import Iterator
from functools import partial
from typing import Any

import pytest

from tests.integration.support import eventually, http, kubectl_json, port_forward, prom

pytestmark = pytest.mark.integration

NAMESPACE = "agentgateway"
STUB = "/stub/v1"  # fixed answers; the keys, limits and masking are the same as for /v1


class Key(str):
    """A key that pytest does not print when a test fails."""

    def __repr__(self) -> str:
        """Hide the value."""
        return "<key>"


@pytest.fixture(scope="module")
def urls() -> Iterator[dict[str, str]]:
    """Port-forward the gateway, the stub model behind it, Prometheus and Tempo."""
    with (
        port_forward(NAMESPACE, {"gateway": 8080, "stub-llm": 8000}) as gateway,
        port_forward("observability", {"kps-prometheus": 9090, "tempo": 3200}) as backends,
    ):
        yield gateway | backends


@pytest.fixture(scope="module")
def keys() -> dict[str, str]:
    """Key of each gateway client."""
    data = kubectl_json(NAMESPACE, "get", "secret", "gateway-clients")["data"]
    return {name: Key(json.loads(base64.b64decode(value))["key"]) for name, value in data.items()}


def chat(urls: dict[str, str], key: str | None, text: str = "hi") -> Any:
    """Send one chat request through the gateway."""
    body = {"model": "stub", "messages": [{"role": "user", "content": text}]}
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    return http(f"{urls['gateway']}{STUB}/chat/completions", body, headers)


def status(urls: dict[str, str], key: str | None, path: str = f"{STUB}/chat/completions") -> int:
    """HTTP status of one request."""
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    body = {"model": "stub", "messages": [{"role": "user", "content": "hi"}]}
    try:
        http(f"{urls['gateway']}{path}", body, headers)
    except urllib.error.HTTPError as err:
        return err.code
    return 200


@pytest.mark.parametrize(
    "path", ["/v1/chat/completions", "/stub/v1/chat/completions", "/mcp", "/a2a"]
)
def test_requests_without_a_valid_key_are_rejected(urls: dict[str, str], path: str) -> None:
    """No key and a wrong key both get 401, on every route."""
    assert [status(urls, None, path), status(urls, "wrong", path)] == [401, 401]


def test_every_client_can_call_the_model(urls: dict[str, str], keys: dict[str, str]) -> None:
    """The answer comes from the stub. Waits if an earlier run used up the limit."""
    for key in keys.values():
        answer = eventually(partial(chat, urls, key))
        assert answer["choices"][0]["message"]["content"] == "stub answer"


def test_reserved_routes_have_no_backend_yet(urls: dict[str, str], keys: dict[str, str]) -> None:
    """The MCP and agent routes answer 503 until P1-04 and P1-09."""
    assert [status(urls, keys["test"], path) for path in ("/mcp", "/a2a")] == [503, 503]


def test_the_model_never_sees_secrets(urls: dict[str, str], keys: dict[str, str]) -> None:
    """Prompts and tool results are masked, ordinary diagnostic text is not."""
    leaks = ["10.244.0.17", "ops@example.com", "sk-abcdefghijklmnop1234"]
    text = f"pod checkout-7648b49844 at {leaks[0]}, owner {leaks[1]}, key {leaks[2]}"
    call = {"id": "c1", "type": "function", "function": {"name": "logs", "arguments": "{}"}}
    messages = [
        {"role": "system", "content": text},
        {"role": "user", "content": text},
        {"role": "assistant", "content": None, "tool_calls": [call]},
        {"role": "tool", "tool_call_id": "c1", "content": text},
    ]
    headers = {"Authorization": f"Bearer {keys['test']}"}
    url = f"{urls['gateway']}{STUB}/chat/completions"
    http(url, {"model": "stub", "messages": messages}, headers)
    seen = http(f"{urls['stub-llm']}/last")["messages"]
    assert [leak for leak in leaks if leak in json.dumps(seen)] == []
    texts = [message["content"] for message in seen if message.get("content")]
    assert len(texts) == 3
    assert all("checkout-7648b49844" in text for text in texts)


def test_requests_are_counted_per_client(urls: dict[str, str], keys: dict[str, str]) -> None:
    """Prometheus knows how many requests and tokens each client used."""
    chat(urls, keys["evals"])
    requests = 'agentgateway_requests_total{client="evals",status="200"}'
    tokens = 'agentgateway_gen_ai_client_token_usage_sum{client="evals"}'
    assert eventually(lambda: prom(urls, f"sum({requests}) > 0"))
    assert eventually(lambda: prom(urls, f"sum({tokens}) > 0"))


def test_a_request_is_traced_in_tempo(urls: dict[str, str], keys: dict[str, str]) -> None:
    """The gateway continues the caller's trace and names the client."""
    trace_id = secrets.token_hex(16)
    headers = {
        "Authorization": f"Bearer {keys['test']}",
        "traceparent": f"00-{trace_id}-{secrets.token_hex(8)}-01",
    }
    body = {"model": "stub", "messages": [{"role": "user", "content": "hi"}]}
    http(f"{urls['gateway']}{STUB}/chat/completions", body, headers)
    trace = eventually(lambda: http(f"{urls['tempo']}/api/traces/{trace_id}"))
    spans = json.dumps(trace)
    assert '"client"' in spans
    assert keys["test"] not in spans


def test_limit_applies_to_one_client_only(urls: dict[str, str], keys: dict[str, str]) -> None:
    """Above 120 requests per minute one client gets 429; its key is not used elsewhere."""
    # The quota is refilled at once, maybe in the middle of this: 240 can pass, but not 241.
    codes = (status(urls, keys["alert-bridge"]) for _ in range(241))
    assert next(codes) == 200
    assert 429 in codes  # stops at the first
    assert status(urls, keys["kagent"]) == 200
