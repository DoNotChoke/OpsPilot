"""JSON over HTTP to a backend, with a span per request and one kind of error."""

import asyncio
from collections.abc import Callable, Mapping
from typing import Any

import httpx2
from opentelemetry import trace

tracer = trace.get_tracer(__name__)


class BackendError(Exception):
    """The backend did not answer, or not with success."""

    def __init__(self, message: str, status: int | None = None) -> None:
        """Keep the HTTP status, if there was an answer."""
        super().__init__(message)
        self.status = status


class HttpSource:
    """A JSON API."""

    def __init__(
        self,
        name: str,
        url: str,
        verify: Any = True,
        headers: Callable[[], Mapping[str, str]] = dict,
        parallel: int = 100,
        transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        """Connect to a backend; `headers` is asked again for every request."""
        self._name, self._headers = name, headers
        self._free = asyncio.Semaphore(parallel)
        self._http = httpx2.AsyncClient(base_url=url, timeout=5, verify=verify, transport=transport)

    async def get(self, path: str, params: Mapping[str, str | int] | None = None) -> Any:
        """Decoded answer of a GET request."""
        text = str((params or {}).get("query") or (params or {}).get("q") or path)
        return await self._send("GET", path, params, {"db.query.text": text})

    async def post(self, path: str, body: Any) -> Any:
        """Decoded answer of a POST request."""
        return await self._send("POST", path, None, {"url.path": path}, body)

    async def patch(
        self, path: str, body: Any, content_type: str, params: Mapping[str, str | int]
    ) -> Any:
        """Decoded answer of a PATCH request."""
        return await self._send("PATCH", path, params, {"url.path": path}, body, content_type)

    async def _send(
        self,
        method: str,
        path: str,
        params: Mapping[str, str | int] | None,
        attributes: Mapping[str, str],
        body: Any = None,
        content_type: str | None = None,
    ) -> Any:
        """Send a request and name what went wrong."""
        headers = dict(self._headers()) | ({"Content-Type": content_type} if content_type else {})
        async with self._free:
            with tracer.start_as_current_span(f"{self._name} query", attributes=dict(attributes)):
                try:
                    response = await self._http.request(
                        method, path, params=dict(params or {}), headers=headers, json=body
                    )
                except httpx2.HTTPError as err:
                    name = type(err).__name__
                    raise BackendError(f"{self._name} did not answer: {name}") from err
        if response.is_error:
            status = response.status_code
            raise BackendError(f"{self._name} answered with status {status}", status)
        return response.json()
