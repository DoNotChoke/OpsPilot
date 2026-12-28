"""Helpers for integration tests that talk to services on the kind cluster."""

import base64
import json
import re
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from typing import Any

import pytest

KUBECTL = ["kubectl", "--context", "kind-opspilot"]


def http(url: str, body: Any = None, headers: dict[str, str] | None = None) -> Any:
    """GET, or POST JSON when a body is given, and decode the JSON response."""
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(
        url, data=data, headers={"Content-Type": "application/json", **(headers or {})}
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.loads(response.read() or b"{}")


def eventually(check: Callable[[], Any], timeout: float = 90) -> Any:
    """Poll until `check` returns something truthy; fail with the last error otherwise."""
    deadline = time.monotonic() + timeout
    last: object = None
    while time.monotonic() < deadline:
        try:
            if last := check():
                return last
        except urllib.error.HTTPError as err:
            last = err
        time.sleep(2)
    pytest.fail(f"no data within {timeout}s; last result: {last!r}")


def kubectl_json(namespace: str, *args: str) -> Any:
    """Run a kubectl query and decode its JSON output; skip when the cluster is unreachable."""
    result = subprocess.run(
        [*KUBECTL, "-n", namespace, *args, "-o", "json"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        pytest.skip(f"kind-opspilot is not reachable: {result.stderr.strip()[-200:]}")
    return json.loads(result.stdout)


@contextmanager
def port_forward(namespace: str, services: Mapping[str, int]) -> Iterator[dict[str, str]]:
    """Forward each service to a free local port and yield base URLs by service name."""
    kubectl_json(namespace, "get", "services")
    processes, urls = [], {}
    try:
        for service, port in services.items():
            process = subprocess.Popen(
                [*KUBECTL, "-n", namespace, "port-forward", f"svc/{service}", f":{port}"],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )
            processes.append(process)
            assert process.stdout is not None
            line = process.stdout.readline()
            match = re.search(r"127\.0\.0\.1:(\d+)", line)
            assert match, f"{service}: {line}"
            urls[service] = f"http://127.0.0.1:{match.group(1)}"
        yield urls
    finally:
        for process in processes:
            process.terminate()


def prom(urls: dict[str, str], query: str) -> Any:
    """Run an instant PromQL query and return its result list."""
    params = urllib.parse.urlencode({"query": query})
    return http(f"{urls['kps-prometheus']}/api/v1/query?{params}")["data"]["result"]


def gateway_key(client: str) -> str:
    """Key of a gateway client."""
    data = kubectl_json("agentgateway", "get", "secret", "gateway-clients")["data"][client]
    return str(json.loads(base64.b64decode(data))["key"])


def s3_status(url: str, path: str, client: str | None, method: str = "GET") -> int:
    """HTTP status of a request to S3, signed with the key of a client."""
    config = [f'url = "{url}/{path}"', f'request = "{method}"']
    if client:
        data = kubectl_json("lakehouse", "get", "secret", f"s3-{client}")["data"]
        names = ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY")
        user = ":".join(base64.b64decode(data[name]).decode() for name in names)
        config += ['aws-sigv4 = "aws:amz:local:s3"', f'user = "{user}"']
    command = ["curl", "-s", "-o", "/dev/null", "-w", "%{http_code}", "-K", "-"]
    text = "\n".join(config)  # over stdin, so that no key is in the list of processes
    out = subprocess.run(command, input=text, capture_output=True, text=True, check=True).stdout
    return int(out)
