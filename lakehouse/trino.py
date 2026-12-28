"""SQL on Trino from this machine: through a port-forward, with HTTPS and a password."""

import base64
import json
import re
import ssl
import subprocess
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

import httpx2

from target.injector import CONTEXT

KUBECTL = ["kubectl", "--context", CONTEXT, "-n", "lakehouse"]

Sql = Callable[[str], list[list[Any]]]


class NotDeployed(Exception):
    """There is no Trino to talk to."""


class QueryFailed(Exception):
    """Trino's own words about a statement that it refused or could not finish."""


def secret(name: str) -> dict[str, str]:
    """Entries of a Secret of the lakehouse."""
    command = [*KUBECTL, "get", "secret", name, "-o", "json"]
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise NotDeployed(result.stderr.strip())
    data = json.loads(result.stdout)["data"]
    return {key: base64.b64decode(value).decode() for key, value in data.items()}


@contextmanager
def forward(port: int = 8443) -> Iterator[str]:
    """Local host and port that lead to Trino."""
    command = [*KUBECTL, "port-forward", "svc/trino", f":{port}"]
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        assert process.stdout is not None
        line = process.stdout.readline()
        found = re.search(r"127\.0\.0\.1:\d+", line)
        if found is None:
            raise NotDeployed(line.strip())
        yield found[0]
    finally:
        process.terminate()
        process.wait()


def run(web: httpx2.Client, sql: str) -> list[list[Any]]:
    """Send one statement and collect its rows, page by page."""
    response = web.post("/v1/statement", content=sql.encode())
    rows: list[list[Any]] = []
    while True:
        if response.status_code != 200:
            raise QueryFailed(f"{response.status_code} {response.text[:300]}")
        answer = response.json()
        if "error" in answer:
            raise QueryFailed(answer["error"]["message"])
        rows += answer.get("data", [])
        if "nextUri" not in answer:
            return rows
        response = web.get(answer["nextUri"])


@contextmanager
def client(user: str) -> Iterator[httpx2.Client]:
    """One connection as one user; through a port-forward every new one costs a second."""
    trusted = ssl.create_default_context(cadata=secret("trino-server")["ca.crt"])
    login = (user, secret("trino-users")[user])
    with forward() as address:
        url = f"https://{address}"
        with httpx2.Client(base_url=url, auth=login, verify=trusted, timeout=60) as web:
            yield web


@contextmanager
def connect(user: str = "admin") -> Iterator[Sql]:
    """A function that runs statements as one user."""
    with client(user) as web:
        yield lambda sql: run(web, sql)
