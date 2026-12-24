"""The commander's tasks in kagent, over A2A through the gateway."""

import uuid
from dataclasses import dataclass
from typing import Any

import httpx2
from opentelemetry import propagate

from services.common.http import BackendError, HttpSource


@dataclass(frozen=True)
class Task:
    """A task in kagent and its A2A state, such as `working` or `input-required`."""

    id: str
    state: str


class Commander:
    """The A2A endpoint of one agent."""

    def __init__(
        self, url: str, key: str, user: str, transport: httpx2.AsyncBaseTransport | None = None
    ) -> None:
        """Use a gateway key; the sessions belong to `user` in the kagent UI."""

        def headers() -> dict[str, str]:
            """Who asks, and the current trace."""
            found = {"Authorization": f"Bearer {key}", "X-User-Id": user}
            propagate.inject(found)
            return found

        self._http = HttpSource("kagent", url, headers=headers, transport=transport)

    async def find(self, context: str) -> Task | None:
        """The task of a context, if there is one. kagent itself does not notice repeats."""
        try:
            found = await self._call("tasks/list", {"contextId": context})
        except BackendError as err:
            if "record not found" in str(err):  # kagent 0.10.7 on a context without a session
                return None
            raise  # anything else does not tell whether there is a task
        tasks = [to_task(task) for task in found.get("tasks") or []]
        return tasks[0] if tasks else None

    async def start(self, context: str, text: str) -> Task:
        """Start a task and return at once; it goes on without a connection."""
        message = {
            "kind": "message",
            "messageId": str(uuid.uuid4()),
            "contextId": context,
            "role": "user",
            "parts": [{"kind": "text", "text": text}],
        }
        params = {"message": message, "configuration": {"blocking": False}}
        return to_task(await self._call("message/send", params))

    async def get(self, task: str) -> Task:
        """The task now."""
        return to_task(await self._call("tasks/get", {"id": task}))

    async def _call(self, method: str, params: dict[str, Any]) -> Any:
        """One JSON-RPC call."""
        body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
        answer = await self._http.post("", body)
        if error := answer.get("error"):
            raise BackendError(f"kagent refused {method}: {error.get('message')}")
        return answer["result"]


def to_task(found: dict[str, Any]) -> Task:
    """The part of a task that matters here."""
    return Task(found["id"], found["status"]["state"])
