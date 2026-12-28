"""The lakehouse on the real cluster: one Iceberg table through Trino and Spark (P2-04)."""

import subprocess
import time
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
import yaml

from lakehouse.submit import POD, run
from lakehouse.trino import connect
from tests.integration.support import KUBECTL, kubectl_json, port_forward, s3_status

pytestmark = pytest.mark.integration

NS = "lakehouse"
PODS = ["seaweedfs-all-in-one", "postgres", "lakekeeper", "trino-coordinator"]


def kubectl(*args: str, stdin: str | None = None) -> str:
    """Run kubectl in the namespace of the lakehouse."""
    command = [*KUBECTL, "-n", NS, *args]
    return subprocess.run(command, input=stdin, capture_output=True, text=True, check=True).stdout


def query(*statements: str) -> list[list[Any]]:
    """Run statements in Trino as admin and return the rows of the last one."""
    rows: list[list[Any]] = []
    with connect() as sql:
        for statement in statements:
            rows = sql(statement)
    return rows


@pytest.fixture(scope="module", autouse=True)
def deployed() -> None:
    """All of this needs profile data."""
    if not kubectl_json(NS, "get", "pods", "-l", "app.kubernetes.io/name=trino")["items"]:
        pytest.skip("the lakehouse is not deployed; run make up PROFILE=data")


@pytest.fixture
def table() -> Iterator[str]:
    """A table with two rows, one of them changed after the insert."""
    name = f"lake.probe.t_{uuid.uuid4().hex[:8]}"
    query(
        "CREATE SCHEMA IF NOT EXISTS lake.probe",
        f"CREATE TABLE {name} (id bigint, name varchar)",
        f"INSERT INTO {name} VALUES (1, 'a'), (2, 'b')",
        f"UPDATE {name} SET name = 'B' WHERE id = 2",
    )
    yield name
    query(f"DROP TABLE {name}")


def test_trino_changes_a_row_and_still_reads_the_older_version(table: str) -> None:
    """What makes it a table and not a folder of files."""
    assert query(f"SELECT * FROM {table} ORDER BY id") == [[1, "a"], [2, "B"]]
    schema, name = table.removeprefix("lake.").split(".")
    history = query(
        f'SELECT snapshot_id FROM lake.{schema}."{name}$snapshots" ORDER BY committed_at'
    )
    before = history[-2][0]
    old = query(f"SELECT * FROM {table} FOR VERSION AS OF {before} ORDER BY id")
    assert old == [[1, "a"], [2, "b"]]


PROBE = """
from lakehouse.spark.session import start
spark = start()
spark.sql("INSERT INTO {table} VALUES (3, 'c')")
spark.sql("UPDATE {table} SET name = 'A' WHERE id = 1")
for row in spark.table("{table}").orderBy("id").collect():
    print("row", row.id, row.name, sep="|")
"""


def test_spark_reads_and_writes_the_same_table(table: str) -> None:
    """Spark sees Trino's changes, and Trino sees Spark's. Same image and settings as the jobs."""
    probe = yaml.safe_load(POD.read_text())
    probe["metadata"]["name"] = "spark-probe"
    [container] = probe["spec"]["containers"]
    script = (
        'printf %s "$PROBE" > /tmp/probe.py && exec spark-submit "--master=local[2]" /tmp/probe.py'
    )
    container |= {"command": ["sh", "-c", script], "args": []}
    container["env"].append({"name": "PROBE", "value": PROBE.format(table=table)})
    log: list[str] = []
    assert run(probe, log.append) == 0, log[-30:]
    assert [line for line in log if line.startswith("row|")] == ["row|1|A", "row|2|B", "row|3|c"]
    assert query(f"SELECT * FROM {table} ORDER BY id") == [[1, "A"], [2, "B"], [3, "c"]]


def test_every_client_has_its_own_key_for_its_own_bucket() -> None:
    """Without a key nothing is visible, and no key can make another bucket."""
    secrets = [kubectl_json(NS, "get", "secret", f"s3-{c}")["data"] for c in ("trino", "spark")]
    assert secrets[0] != secrets[1]
    with port_forward(NS, {"seaweedfs-all-in-one": 8333}) as urls:
        s3 = urls["seaweedfs-all-in-one"]
        assert s3_status(s3, "lake?list-type=2", None) == 403
        for client in ("lakekeeper", "trino", "spark"):
            assert s3_status(s3, "lake?list-type=2", client) == 200
            assert s3_status(s3, "other-bucket", client, "PUT") == 403
        for client, status in {"spark": 200, "trino": 403, "lakekeeper": 403}.items():
            assert s3_status(s3, "landing?list-type=2", client) == status, client
        assert s3_status(s3, "landing/probe", "spark", "PUT") == 403


def test_other_pods_reach_only_the_port_that_asks_for_a_key() -> None:
    """From change-publisher: the filer would show every file, Lakekeeper every table."""
    code = """
import socket, sys
from concurrent.futures import ThreadPoolExecutor
def reach(target):
    host, port = target.split(":")
    try:
        socket.create_connection((host + ".lakehouse", int(port)), 3).close()
        return target
    except OSError:
        return ""
print(*ThreadPoolExecutor().map(reach, sys.argv[1:]))
"""
    s3 = "seaweedfs-all-in-one"
    targets = [f"{s3}:{port}" for port in (8333, 8888, 9333, 8080)]
    targets += ["lakekeeper:8181", "trino:8080", "trino:8443"]
    command = [*KUBECTL, "-n", "opspilot", "exec", "deploy/change-publisher", "--"]
    command += ["python", "-c", code, *targets]
    out = subprocess.run(command, capture_output=True, text=True, check=True).stdout
    assert out.split() == [f"{s3}:8333", "trino:8443"]


def test_the_data_survives_a_restart_of_all_four_pods(table: str) -> None:
    """Tables are in SeaweedFS, their names in Postgres; both have a volume."""
    pods = [pod["metadata"]["name"] for pod in kubectl_json(NS, "get", "pods")["items"]]
    old = [pod for pod in pods if pod.startswith(tuple(PODS)) and "migration" not in pod]
    assert len(old) == 4
    kubectl("delete", "pod", *old)
    start = time.monotonic()
    for kind in ("statefulset/postgres", *(f"deploy/{n}" for n in PODS if n != "postgres")):
        kubectl("rollout", "status", kind, "--timeout=180s")
    print(f"all four ready again after {time.monotonic() - start:.0f} s")
    assert query(f"SELECT * FROM {table} ORDER BY id") == [[1, "a"], [2, "B"]]
