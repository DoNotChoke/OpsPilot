"""Prepare Lakekeeper: initialise it once and point each warehouse at its bucket.

Runs in a pod after every sync. Only the standard library, since the image has nothing else.
"""

import json
import os
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from typing import Any

WAREHOUSES = ("lake", "truth")  # no key of an agent opens the second
Call = Callable[[str, str, Any], Any]


def storage(name: str, env: Mapping[str, str]) -> dict[str, Any]:
    """Where a warehouse lies, in the bucket of the same name, and with which key.

    Clients get neither keys nor signatures from Lakekeeper: each has an S3 key of its own.
    """
    return {
        "storage-profile": {
            "type": "s3",
            "bucket": name,
            "key-prefix": "warehouse",
            "region": "local",
            "endpoint": env["S3_ENDPOINT_URL"],
            "flavor": "s3-compat",
            "path-style-access": True,
            "sts-enabled": False,
            "remote-signing-enabled": False,  # with SeaweedFS a signed request can be changed
        },
        "storage-credential": {
            "type": "s3",
            "credential-type": "access-key",
            "aws-access-key-id": env["AWS_ACCESS_KEY_ID"],
            "aws-secret-access-key": env["AWS_SECRET_ACCESS_KEY"],
        },
    }


def prepare(call: Call, name: str, wanted: dict[str, Any]) -> str:
    """Create the warehouse or renew its key; returns what was done."""
    if not call("GET", "/management/v1/info", None)["bootstrapped"]:
        call("POST", "/management/v1/bootstrap", {"accept-terms-of-use": True})
    found = call("GET", "/management/v1/warehouse", None)["warehouses"]
    ids = [item["warehouse-id"] for item in found if item["name"] == name]
    if ids:
        call("POST", f"/management/v1/warehouse/{ids[0]}/storage", wanted)
        return "renewed"
    call("POST", "/management/v1/warehouse", {"warehouse-name": name, **wanted})
    return "created"


def http(url: str) -> Call:
    """Calls to one server; the error names what it answered."""

    def call(method: str, path: str, body: Any) -> Any:
        """Send JSON and decode the answer."""
        data = None if body is None else json.dumps(body).encode()
        headers = {"Content-Type": "application/json"}
        request = urllib.request.Request(url + path, data, headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=30) as answer:
                return json.loads(answer.read() or b"null")
        except urllib.error.HTTPError as err:
            text = err.read().decode(errors="replace")[:600]
            raise OSError(f"{method} {path}: {err.code} {text}") from None

    return call


def main() -> None:
    """Try until everything is up: the other pods start at the same time."""
    call = http(os.environ["LAKEKEEPER_URL"])
    deadline = time.monotonic() + 600
    while True:
        try:
            for name in WAREHOUSES:
                print(f"warehouse {name} {prepare(call, name, storage(name, os.environ))}")
            return
        except OSError as err:
            print(f"not yet: {err}")
            if time.monotonic() > deadline:
                raise
        time.sleep(5)


if __name__ == "__main__":
    main()
