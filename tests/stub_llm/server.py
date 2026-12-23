"""A stand-in for the model, driven by the prompt. It tests wiring, never agent quality.

`CALL <tool> <json arguments>` makes it call that tool; after a tool result it repeats the result.
Anything else gets a fixed answer.
"""

import json
import re
import time
import uuid
from collections.abc import Mapping
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

SCRIPT = re.compile(r"CALL (\S+) (\{.*\})", re.DOTALL)


def text_of(message: Mapping[str, Any]) -> str:
    """Text of a message whose content is a string or a list of parts."""
    content = message.get("content") or ""
    if isinstance(content, str):
        return content
    return "".join(part.get("text", "") for part in content)


def reply_to(request: Mapping[str, Any]) -> dict[str, Any]:
    """The assistant message for a chat request."""
    last = request["messages"][-1]
    if last["role"] == "tool":
        return {"role": "assistant", "content": f"tool result: {text_of(last)}"}
    script = SCRIPT.search(text_of(last))
    if last["role"] != "user" or not script:
        return {"role": "assistant", "content": "stub answer"}
    name, arguments = script.groups()
    tools = [tool["function"]["name"] for tool in request.get("tools") or []]
    if name not in tools:
        have = ", ".join(tools)
        return {"role": "assistant", "content": f"no such tool: {name}; have: {have}"}
    call = {"name": name, "arguments": arguments}
    call_id = f"call_{uuid.uuid4().hex[:12]}"
    return {
        "role": "assistant",
        "content": None,
        "tool_calls": [{"id": call_id, "type": "function", "function": call}],
    }


class Handler(BaseHTTPRequestHandler):
    """OpenAI chat completions, plus GET /last to see what the gateway forwarded."""

    protocol_version = "HTTP/1.1"
    last: Any = None

    def _reply(self, body: Any) -> None:
        """Send JSON."""
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        """The last request body; also serves as health check."""
        self._reply(Handler.last)

    def do_POST(self) -> None:
        """Remember the request and answer it."""
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        Handler.last = request
        message = reply_to(request)
        reason = "tool_calls" if "tool_calls" in message else "stop"
        self._reply(
            {
                "id": "chatcmpl-stub",
                "object": "chat.completion",
                "created": int(time.time()),
                "model": request.get("model", "stub"),
                "choices": [{"index": 0, "message": message, "finish_reason": reason}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12},
            }
        )

    def log_message(self, format: str, *args: Any) -> None:
        """Stay quiet: prompts do not belong in logs."""


if __name__ == "__main__":
    ThreadingHTTPServer(("", 8000), Handler).serve_forever()
