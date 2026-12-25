"""Talk to kagent agents over A2A, as a person in the UI or the eval harness does."""

import json
import urllib.request
import uuid
from typing import Any

TIMEOUT = 900  # an approved action is verified for minutes before the answer comes
USER = "integration-test"


def call(
    url: str, agent: str, method: str, params: dict[str, Any], user: str = USER
) -> dict[str, Any]:
    """One JSON-RPC call to an agent; the result is a task. Each user has their own tasks."""
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    request = urllib.request.Request(
        f"{url}/api/a2a/kagent/{agent}/",
        json.dumps(body).encode(),
        {"Content-Type": "application/json", "X-User-Id": user},
    )
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
        answer = json.loads(response.read())
    if error := answer.get("error"):
        raise RuntimeError(f"kagent refused {method}: {error}")
    task: dict[str, Any] = answer["result"]
    return task


def send(
    url: str,
    agent: str,
    part: dict[str, Any],
    paused: dict[str, Any] | None = None,
    user: str = USER,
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
    return call(url, agent, "message/send", {"message": message}, user)


def ask(url: str, agent: str, text: str) -> dict[str, Any]:
    """Start a task with a text message."""
    return send(url, agent, {"kind": "text", "text": text})


def confirmations(task: dict[str, Any]) -> list[dict[str, Any]]:
    """The approval requests in a paused task."""
    parts = (task["status"].get("message") or {}).get("parts", [])
    data = [part["data"] for part in parts if part["kind"] == "data"]
    return [d["args"] for d in data if d.get("name") == "adk_request_confirmation"]


def pending_calls(task: dict[str, Any]) -> list[dict[str, Any]]:
    """Tool calls waiting for approval; for a child agent's call, the child's own call."""
    calls = []
    for args in confirmations(task):
        nested = (args["toolConfirmation"].get("payload") or {}).get("hitl_parts")
        calls += [part["originalFunctionCall"] for part in nested or [args]]
    return calls


def child_tasks(task: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """Name and paused task of each child agent that a paused task waits for."""
    payloads = [args["toolConfirmation"].get("payload") or {} for args in confirmations(task)]
    return [
        (
            p["subagent_name"].split("__NS__")[1].replace("_", "-"),
            {"id": p["task_id"], "contextId": p["context_id"]},
        )
        for p in payloads
        if p.get("task_id")
    ]


def decide(
    url: str, agent: str, paused: dict[str, Any], decision: str, user: str = USER
) -> dict[str, Any]:
    """Answer a paused task with `approve` or `reject`.

    kagent does not pass a rejection on, so the child's task is rejected here as well;
    otherwise it stays paused and could still be approved later. The model sometimes proposes the
    same again after a rejection, so this repeats until nothing waits.
    """
    part = {"kind": "data", "data": {"decision_type": decision}}
    if decision == "reject":
        for child, task in child_tasks(paused):
            for _ in range(3):
                if send(url, child, part, task, user)["status"]["state"] != "input-required":
                    break
    return send(url, agent, part, paused, user)


def answer_text(task: dict[str, Any]) -> str:
    """Text of the finished task."""
    parts = [part for artifact in task.get("artifacts") or [] for part in artifact["parts"]]
    return "".join(part.get("text", "") for part in parts)


def results(task: dict[str, Any], tool: str) -> list[Any]:
    """What a tool, or a child agent, returned in this task, oldest first."""
    parts = [part for message in task.get("history") or [] for part in message["parts"]]
    data = [part["data"] for part in parts if part["kind"] == "data"]
    return [d["response"] for d in data if d.get("name") == tool and "response" in d]
