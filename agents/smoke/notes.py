"""A harmless MCP server for the approval tests: one tool that stores a note in memory.

Temporary: P1-05 replaces it with action-mcp. GET /notes shows which calls really ran.
"""

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

WRITE_NOTE = {
    "name": "write_note",
    "description": "Store a short note.",
    "inputSchema": {
        "type": "object",
        "properties": {"text": {"type": "string"}},
        "required": ["text"],
    },
}
NOTES: list[str] = []


def result_of(method: str, params: dict[str, Any]) -> dict[str, Any] | None:
    """Result of an MCP request, or None for a method this server does not have."""
    if method == "initialize":
        return {
            "protocolVersion": params["protocolVersion"],
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "notes", "version": "0"},
        }
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": [WRITE_NOTE]}
    if method == "tools/call" and params["name"] == "write_note":
        text = str(params["arguments"]["text"])
        NOTES.append(text)
        return {"content": [{"type": "text", "text": f"saved {text}"}], "isError": False}
    return None


class Notes(BaseHTTPRequestHandler):
    """MCP over streamable HTTP with plain JSON answers, no sessions and no event stream."""

    protocol_version = "HTTP/1.1"

    def _reply(self, status: int, body: Any = None) -> None:
        """Send a status with an optional JSON body."""
        data = b"" if body is None else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        """The stored notes; 405 on /mcp, which means there is no event stream."""
        if self.path == "/notes":
            self._reply(200, NOTES)
        else:
            self._reply(405)

    def do_POST(self) -> None:
        """Answer one JSON-RPC message; notifications have no id and get no body."""
        message = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if "id" not in message:
            self._reply(202)
            return
        answer: dict[str, Any] = {"jsonrpc": "2.0", "id": message["id"]}
        result = result_of(message["method"], message.get("params") or {})
        if result is None:
            answer["error"] = {"code": -32601, "message": "method not found"}
        else:
            answer["result"] = result
        self._reply(200, answer)

    def log_message(self, format: str, *args: Any) -> None:
        """Stay quiet."""


if __name__ == "__main__":
    ThreadingHTTPServer(("", 8000), Notes).serve_forever()
