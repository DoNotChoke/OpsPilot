"""Where the generated files go: the bucket `landing` or a folder."""

import base64
import gzip
import json
import re
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Protocol

import boto3
from botocore.config import Config as Options

from target.injector import CONTEXT

KUBECTL = ["kubectl", "--context", CONTEXT, "-n", "lakehouse"]
BUCKET = "landing"


class Store(Protocol):
    """Something that keeps files by name."""

    def write(self, name: str, content: bytes) -> None:
        """Create or replace a file."""

    def read(self, name: str) -> bytes:
        """Content of a file."""


class Folder:
    """Files on this machine."""

    def __init__(self, path: str) -> None:
        """The folder need not exist yet."""
        self.path = Path(path)

    def write(self, name: str, content: bytes) -> None:
        """Create or replace a file."""
        path = self.path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)

    def read(self, name: str) -> bytes:
        """Content of a file."""
        return (self.path / name).read_bytes()


class Bucket:
    """The bucket `landing`, through any S3 server."""

    def __init__(self, url: str, key: str, secret: str) -> None:
        """Connect with the key of the client `generator`."""
        self.client = boto3.client(
            "s3",
            endpoint_url=url,
            aws_access_key_id=key,
            aws_secret_access_key=secret,
            region_name="local",
            config=Options(s3={"addressing_style": "path"}, retries={"max_attempts": 5}),
        )

    def write(self, name: str, content: bytes) -> None:
        """Create or replace a file."""
        self.client.put_object(Bucket=BUCKET, Key=name, Body=content)

    def read(self, name: str) -> bytes:
        """Content of a file."""
        content: bytes = self.client.get_object(Bucket=BUCKET, Key=name)["Body"].read()
        return content


def _secret() -> tuple[str, str]:
    """The S3 key that `make up` created for the generator."""
    command = [*KUBECTL, "get", "secret", "s3-generator", "-o", "json"]
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise ConnectionError(f"no lakehouse, run make up PROFILE=data: {result.stderr.strip()}")
    data = json.loads(result.stdout)["data"]
    key, secret = (data[name] for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"))
    return base64.b64decode(key).decode(), base64.b64decode(secret).decode()


@contextmanager
def landing() -> Iterator[tuple[str, str, str]]:
    """Address and key of the bucket on the cluster, while a port-forward is open."""
    key, secret = _secret()
    command = [*KUBECTL, "port-forward", "svc/seaweedfs-all-in-one", ":8333"]
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        assert process.stdout is not None
        line = process.stdout.readline()
        found = re.search(r"127\.0\.0\.1:\d+", line)
        if found is None:
            raise ConnectionError(line.strip())
        yield f"http://{found[0]}", key, secret
    finally:
        process.terminate()
        process.wait()


def pack(lines: list[str]) -> bytes:
    """Lines as a gzip file without a date in it, so that equal lines give equal bytes."""
    text = "".join(f"{line}\n" for line in lines)
    return gzip.compress(text.encode(), compresslevel=6, mtime=0)


def unpack(content: bytes) -> list[str]:
    """The lines of such a file."""
    return gzip.decompress(content).decode().splitlines()
