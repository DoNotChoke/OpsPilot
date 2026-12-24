"""A stand-in for the model, driven by the prompt. It tests wiring, never agent quality.

`CALL <tool> <json arguments>` makes it call that tool; after a tool result it repeats the result.
`name=value` for every required parameter of a tool also makes it call that tool. Anything else
gets a fixed answer. With `stream` the same answer comes in pieces.
"""

import json
import re
import time
import uuid
from collections.abc import Mapping
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

SCRIPT = re.compile(r"CALL (\S+) (\{.*\})", re.DOTALL)
VALUE = re.compile(r"(\w+)=([\w-]+)")


def text_of(message: Mapping[str, Any]) -> str:
    """Text of a message whose content is a string or a list of parts."""
    content = message.get("content") or ""
    if isinstance(content, str):
        return content
    return "".join(part.get("text", "") for part in content)


def asked_for(text: str, tools: list[Any]) -> tuple[str, str] | None:
    """Tool and arguments, if the text gives a value for all that a tool requires."""
    values = dict(VALUE.findall(text))
    for tool in tools:
        required = tool["function"].get("parameters", {}).get("required")
        if required and values.keys() >= set(required):
            return tool["function"]["name"], json.dumps({name: values[name] for name in required})
    return None


def reply_to(request: Mapping[str, Any]) -> dict[str, Any]:
    """The assistant message for a chat request."""
    last = request["messages"][-1]
    if last["role"] == "tool":
        return {"role": "assistant", "content": f"tool result: {text_of(last)}"}
    offered = request.get("tools") or []
    script = SCRIPT.search(text_of(last))
    wanted = script.groups() if script else asked_for(text_of(last), offered)
    if last["role"] != "user" or not wanted:
        return {"role": "assistant", "content": "stub answer"}
    name, arguments = wanted
    tools = [tool["function"]["name"] for tool in offered]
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


def pieces_of(message: Mapping[str, Any], reason: str, usage: Any) -> list[dict[str, Any]]:
    """The chunks of a streamed answer: one per word or tool call, the reason, the usage."""
    deltas: list[dict[str, Any]] = [{"role": "assistant", "content": ""}]
    deltas += [{"content": word} for word in re.findall(r"\S+\s*", message["content"] or "")]
    calls = message.get("tool_calls") or []
    deltas += [{"tool_calls": [{"index": i, **call}]} for i, call in enumerate(calls)]
    choices: list[list[dict[str, Any]]] = [
        [{"index": 0, "delta": delta, "finish_reason": None}] for delta in deltas
    ]
    choices.append([{"index": 0, "delta": {}, "finish_reason": reason}])
    chunks: list[dict[str, Any]] = [{"choices": choice} for choice in choices]
    return [*chunks, {"choices": [], "usage": usage}] if usage else chunks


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

    def _stream(self, chunks: list[dict[str, Any]]) -> None:
        """Send server-sent events; the end of the connection ends the answer."""
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        for data in [*(json.dumps(chunk) for chunk in chunks), "[DONE]"]:
            self.wfile.write(f"data: {data}\n\n".encode())
            self.wfile.flush()

    def do_GET(self) -> None:
        """The last request body; also serves as health check."""
        self._reply(Handler.last)

    def do_POST(self) -> None:
        """Remember the request and answer it."""
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        Handler.last = request
        message = reply_to(request)
        reason = "tool_calls" if "tool_calls" in message else "stop"
        usage = {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12}
        common = {
            "id": "chatcmpl-stub",
            "created": int(time.time()),
            "model": request.get("model", "stub"),
        }
        if request.get("stream"):
            asked = (request.get("stream_options") or {}).get("include_usage")
            chunks = pieces_of(message, reason, usage if asked else None)
            kind = {"object": "chat.completion.chunk"}
            self._stream([{**common, **kind, **chunk} for chunk in chunks])
            return
        choice = {"index": 0, "message": message, "finish_reason": reason}
        self._reply({**common, "object": "chat.completion", "choices": [choice], "usage": usage})

    def log_message(self, format: str, *args: Any) -> None:
        """Stay quiet: prompts do not belong in logs."""


if __name__ == "__main__":
    ThreadingHTTPServer(("", 8000), Handler).serve_forever()
