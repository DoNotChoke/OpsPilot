"""Talk to kagent agents over A2A, the way alert-bridge and the eval harness will."""

import json
import urllib.request
import uuid
from typing import Any


def send(
    url: str, agent: str, part: dict[str, Any], paused: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Send one message part and wait for the task; `paused` is the task it answers."""
    message: dict[str, Any] = {
        "kind": "message",
        "messageId": str(uuid.uuid4()),
        "role": "user",
        "parts": [part],
    }
    if paused:
        message |= {"taskId": paused["id"], "contextId": paused["contextId"]}
    body = {"jsonrpc": "2.0", "id": 1, "method": "message/send", "params": {"message": message}}
    request = urllib.request.Request(
        f"{url}/api/a2a/kagent/{agent}/",
        json.dumps(body).encode(),
        {"Content-Type": "application/json", "X-User-Id": "integration-test"},
    )
    with urllib.request.urlopen(request, timeout=60) as response:
        answer = json.loads(response.read())
    assert "error" not in answer, answer["error"]
    task: dict[str, Any] = answer["result"]
    return task


def ask(url: str, agent: str, text: str) -> dict[str, Any]:
    """Start a task with a text message."""
    return send(url, agent, {"kind": "text", "text": text})


def decide(url: str, agent: str, paused: dict[str, Any], decision: str) -> dict[str, Any]:
    """Answer a paused task with `approve` or `reject`."""
    return send(url, agent, {"kind": "data", "data": {"decision_type": decision}}, paused)


def pending_calls(task: dict[str, Any]) -> list[dict[str, Any]]:
    """Tool calls waiting for approval; for a child agent's call, the child's own call."""
    calls = []
    for part in (task["status"].get("message") or {}).get("parts", []):
        if part["kind"] != "data" or part["data"].get("name") != "adk_request_confirmation":
            continue
        args = part["data"]["args"]
        nested = (args["toolConfirmation"].get("payload") or {}).get("hitl_parts")
        calls += [p["originalFunctionCall"] for p in nested or [args]]
    return calls


def answer_text(task: dict[str, Any]) -> str:
    """Text of the finished task."""
    parts = [part for artifact in task.get("artifacts") or [] for part in artifact["parts"]]
    return "".join(part.get("text", "") for part in parts)
