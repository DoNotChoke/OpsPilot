"""A Spark on this machine with a lakehouse in a folder."""

import hashlib
import os
import re
import shutil
import urllib.request
from collections.abc import Iterator
from pathlib import Path

import pytest
from pyspark.sql import SparkSession

from lakehouse.spark.session import start

DOCKERFILE = Path(__file__).resolve().parents[2] / "lakehouse/Dockerfile"
CACHE = Path.home() / ".cache/opspilot"
JAVAS = (
    os.environ.get("JAVA_HOME_21_X64", ""),  # GitHub's runners
    "/opt/homebrew/opt/openjdk@21/libexec/openjdk.jdk/Contents/Home",
    os.environ.get("JAVA_HOME", ""),
)


def iceberg() -> Path:
    """The same library as in the image. It is downloaded once."""
    text = DOCKERFILE.read_text()
    found = re.search(r"sha256:(\w+) \\\n +\$MAVEN/(\S+/(iceberg-spark-runtime\S+\.jar))", text)
    maven = re.search(r"ARG MAVEN=(\S+)", text)
    assert found and maven
    checksum, path, name = found.groups()
    jar = CACHE / name
    if not jar.exists():
        CACHE.mkdir(parents=True, exist_ok=True)
        with urllib.request.urlopen(f"{maven[1]}/{path}", timeout=60) as response:
            content = response.read()
        assert hashlib.sha256(content).hexdigest() == checksum
        part = jar.with_suffix(f".{os.getpid()}")
        part.write_bytes(content)
        part.replace(jar)
    return jar


@pytest.fixture(scope="session")
def spark(tmp_path_factory: pytest.TempPathFactory) -> Iterator[SparkSession]:
    """One session for all tests; it needs a few seconds to start."""
    java = next((path for path in JAVAS if path and Path(path, "bin/java").exists()), None)
    if java:
        os.environ["JAVA_HOME"] = java
    elif not shutil.which("java"):
        pytest.fail("Spark needs Java: brew install openjdk@21")
    settings = {
        "spark.master": "local[2]",
        "spark.jars": str(iceberg()),
        "spark.sql.catalog.lake.type": "hadoop",
        "spark.sql.catalog.lake.warehouse": str(tmp_path_factory.mktemp("warehouse")),
        "spark.sql.shuffle.partitions": "2",
        "spark.driver.host": "127.0.0.1",
        "spark.driver.bindAddress": "127.0.0.1",
    }
    session = start(settings)
    yield session
    session.stop()
