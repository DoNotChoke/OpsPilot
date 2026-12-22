"""A stand-in for the model: always the same answer. It tests wiring, never agent quality."""

import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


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
        """Remember the request and return a fixed completion."""
        Handler.last = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        message = {"role": "assistant", "content": "stub answer"}
        self._reply(
            {
                "id": "chatcmpl-stub",
                "object": "chat.completion",
                "created": int(time.time()),
                "model": Handler.last.get("model", "stub"),
                "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12},
            }
        )

    def log_message(self, format: str, *args: Any) -> None:
        """Stay quiet: prompts do not belong in logs."""


if __name__ == "__main__":
    ThreadingHTTPServer(("", 8000), Handler).serve_forever()
