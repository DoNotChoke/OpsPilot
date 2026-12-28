"""A Spark on this machine with a lakehouse in a folder."""

import os
import re
import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest
from pyspark.sql import SparkSession

from lakehouse.spark.session import start

DOCKERFILE = Path(__file__).resolve().parents[2] / "lakehouse/Dockerfile"
JAVAS = (
    os.environ.get("JAVA_HOME", ""),
    os.environ.get("JAVA_HOME_21_X64", ""),  # GitHub's runners
    "/opt/homebrew/opt/openjdk@21/libexec/openjdk.jdk/Contents/Home",
)


@pytest.fixture(scope="session")
def spark(tmp_path_factory: pytest.TempPathFactory) -> Iterator[SparkSession]:
    """One session for all tests; it needs a few seconds to start."""
    java = next((path for path in JAVAS if path and Path(path, "bin/java").exists()), None)
    if java is None and (os.environ.get("CI") or shutil.which("java") is None):
        pytest.fail("Spark needs Java: brew install openjdk@21")
    if java:
        os.environ["JAVA_HOME"] = java
    found = re.search(r"/(iceberg-spark-runtime-[\d._]+)/([\d.]+)/", DOCKERFILE.read_text())
    assert found
    settings = {
        "spark.master": "local[2]",
        "spark.jars.packages": f"org.apache.iceberg:{found[1]}:{found[2]}",
        "spark.sql.catalog.lake.type": "hadoop",
        "spark.sql.catalog.lake.warehouse": str(tmp_path_factory.mktemp("warehouse")),
        "spark.sql.shuffle.partitions": "2",
        "spark.driver.host": "127.0.0.1",
        "spark.driver.bindAddress": "127.0.0.1",
    }
    session = start(settings)
    yield session
    session.stop()
