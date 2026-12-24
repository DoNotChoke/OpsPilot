"""Checks on agents/ and the scripted model; tests/integration/test_kagent.py has the rest."""

import json
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
import yaml

from agents.smoke.notes import Notes
from tests.stub_llm.server import Handler, reply_to

ROOT = Path(__file__).resolve().parents[1]
TOOLS = [{"type": "function", "function": {"name": "write_note", "parameters": {}}}]


def user(text: str) -> dict[str, str]:
    """A user message."""
    return {"role": "user", "content": text}


def ask(text: str, tools: Any = TOOLS) -> dict[str, Any]:
    """The stub's message for one user message."""
    return reply_to({"messages": [user(text)], "tools": tools})


def agent_specs() -> dict[str, dict[str, Any]]:
    """Agents in agents/smoke/, by name."""
    docs = [
        doc
        for path in (ROOT / "agents/smoke").glob("*.yaml")
        for doc in yaml.safe_load_all(path.read_text())
        if doc and doc["kind"] == "Agent"
    ]
    return {doc["metadata"]["name"]: doc["spec"]["declarative"] for doc in docs}


def kagent_values() -> dict[str, Any]:
    """Helm values of kagent."""
    values: dict[str, Any] = yaml.safe_load((ROOT / "agents/values/kagent.yaml").read_text())
    return values


def test_the_prompt_scripts_a_tool_call() -> None:
    """The test decides which tool the model calls, so every path can be tested."""
    message = ask('CALL write_note {"text": "hi"}')
    [call] = message["tool_calls"]
    assert call["function"]["name"] == "write_note"
    assert json.loads(call["function"]["arguments"]) == {"text": "hi"}


def test_each_scripted_call_has_its_own_id() -> None:
    """Approvals are matched by call id."""
    ids = [ask("CALL write_note {}")["tool_calls"][0]["id"] for _ in range(2)]
    assert ids[0] != ids[1]


def test_a_script_can_hold_the_script_of_a_child_agent() -> None:
    """The parent's argument is the child's prompt."""
    inner = 'CALL write_note {"text": "hi"}'
    tools = [{"type": "function", "function": {"name": "child"}}]
    [call] = ask(f"CALL child {json.dumps({'request': inner})}", tools)["tool_calls"]
    assert json.loads(call["function"]["arguments"])["request"] == inner


def test_the_stub_reports_the_tool_result_and_stops() -> None:
    """After a tool result there is no second call, or the agent would loop."""
    messages = [user("CALL write_note {}"), {"role": "tool", "content": "saved"}]
    assert reply_to({"messages": messages, "tools": TOOLS}) == {
        "role": "assistant",
        "content": "tool result: saved",
    }


def test_a_tool_the_agent_does_not_have_is_not_called() -> None:
    """A wrong tool name in a test fails visibly."""
    assert ask("CALL drop_table {}")["content"] == "no such tool: drop_table; have: write_note"


def test_ordinary_text_gets_the_fixed_answer() -> None:
    """Content may also be a list of parts."""
    parts = [{"type": "text", "text": "hi"}]
    assert ask("hi")["content"] == "stub answer"
    assert reply_to({"messages": [{"role": "user", "content": parts}]})["content"] == "stub answer"


@pytest.fixture
def serve() -> Iterator[Any]:
    """Start handlers on free ports."""
    servers: list[ThreadingHTTPServer] = []

    def start(handler: type[BaseHTTPRequestHandler]) -> str:
        """Serve one handler and return its URL."""
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        servers.append(server)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return f"http://127.0.0.1:{server.server_port}"

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


def post(url: str, body: Any) -> tuple[int, Any]:
    """POST JSON; status and decoded body."""
    request = urllib.request.Request(url, json.dumps(body).encode(), {"Content-Type": "text/json"})
    with urllib.request.urlopen(request, timeout=5) as response:
        raw = response.read()
        return response.status, json.loads(raw) if raw else None


def test_a_tool_call_ends_with_the_right_finish_reason(serve: Any) -> None:
    """Clients look at finish_reason to decide whether to run tools."""
    url = serve(Handler)
    for text, reason in (("CALL write_note {}", "tool_calls"), ("hi", "stop")):
        _, body = post(url, {"messages": [user(text)], "tools": TOOLS})
        assert body["choices"][0]["finish_reason"] == reason


def test_the_notes_tool_records_that_it_ran(serve: Any) -> None:
    """GET /notes is the proof that an approved call ran and a rejected one did not."""
    url = serve(Notes)
    call = {"name": "write_note", "arguments": {"text": "n1"}}
    status, body = post(
        url + "/mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": call}
    )
    assert (status, body["result"]["isError"]) == (200, False)
    with urllib.request.urlopen(url + "/notes", timeout=5) as response:
        assert "n1" in json.loads(response.read())


def test_the_notes_server_speaks_mcp(serve: Any) -> None:
    """Handshake, tool list, notifications without a body, and an error for other methods."""
    url = serve(Notes) + "/mcp"
    hello = {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {}}
    _, body = post(url, {"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": hello})
    assert body["result"]["protocolVersion"] == "2025-06-18"
    assert post(url, {"jsonrpc": "2.0", "method": "notifications/initialized"}) == (202, None)
    _, body = post(url, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert [tool["name"] for tool in body["result"]["tools"]] == ["write_note"]
    _, body = post(url, {"jsonrpc": "2.0", "id": 2, "method": "resources/list"})
    assert body["error"]["code"] == -32601
    with pytest.raises(urllib.error.HTTPError, match="405"):
        urllib.request.urlopen(url, timeout=5)


def test_the_tools_server_can_only_read_the_shop() -> None:
    """Chaos objects and other namespaces would tell an agent the answer (L4)."""
    tools = kagent_values()["kagent-tools"]
    assert tools["rbac"] == {
        "readOnly": True,
        "allowSecrets": False,
        "namespaces": ["kagent", "shop"],
    }
    assert tools["tools"]["enabledTools"] == ["k8s"]
    assert "--read-only" in tools["tools"]["args"]


def test_kagent_manages_only_its_own_namespace() -> None:
    """By default the controller could write everywhere."""
    assert kagent_values()["rbac"]["namespaces"] == ["kagent"]


def test_every_tool_that_writes_needs_approval() -> None:
    """Only the notes tool writes, and only the child agent has it."""
    specs = agent_specs()
    gated = {
        name: server.get("requireApproval")
        for name, spec in specs.items()
        for tool in spec["tools"]
        if (server := tool.get("mcpServer")) and "write_note" in server["toolNames"]
    }
    assert gated == {"approval-child": ["write_note"]}
    assert set(specs) == {"k8s-smoke", "stub-smoke", "approval-child", "approval-parent"}


def test_only_the_real_question_goes_to_the_real_model() -> None:
    """The others follow a script, so their tests also pass without a GPU."""
    models = {name: spec["modelConfig"] for name, spec in agent_specs().items()}
    assert {name for name, model in models.items() if model != "stub"} == {"k8s-smoke"}


def test_every_agent_has_requests_and_limits() -> None:
    """kagent's default is 384 Mi per agent, too much for the budget of 11 GiB."""
    for name, spec in agent_specs().items():
        resources = spec["deployment"]["resources"]
        assert {"cpu", "memory"} <= set(resources["requests"]), name
        assert "memory" in resources["limits"], name
