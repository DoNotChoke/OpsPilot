"""The truth on the real cluster: who tries to read it as an agent gets nothing (P2-04)."""

import uuid
from collections.abc import Iterator

import httpx2
import pytest

from lakehouse.trino import QueryFailed, Sql, client, connect, forward
from target.truth_sync import TABLE, sync
from tests.integration.support import kubectl_json, port_forward, s3_status

pytestmark = pytest.mark.integration

PROBE = f"probe_{uuid.uuid4().hex[:8]}"
TRUTH = f"truth.{PROBE}"
RECORD = {
    "injection_id": "inj-0001",
    "scenario_id": "S01",
    "incident_hint": None,
    "target_service": "payment",
    "fault_type": "latency",
    "t_start": "2026-12-21T08:10:00Z",
    "t_end": "2026-12-21T08:25:00Z",
    "expected_action_kinds": ["none", "escalate"],
    "params": {"note": "it's slow", "delay_ms": 800},
}


@pytest.fixture(scope="module")
def admin() -> Iterator[Sql]:
    """The user that writes the truth and may see everything."""
    if not kubectl_json("lakehouse", "get", "pods", "-l", "app.kubernetes.io/name=trino")["items"]:
        pytest.skip("the lakehouse is not deployed; run make up PROFILE=data")
    with connect() as sql:
        yield sql


@pytest.fixture(scope="module")
def agents(admin: Sql) -> Iterator[Sql]:
    """The user that agents get, next to a truth and a table that it may read."""
    sync(admin, [RECORD], TRUTH)
    admin("CREATE SCHEMA IF NOT EXISTS lake.bronze")
    admin(f"CREATE TABLE lake.bronze.{PROBE} AS SELECT 7 AS n")
    admin(f"CREATE SCHEMA lake.{PROBE}")
    admin(f"CREATE TABLE lake.{PROBE}.hidden AS SELECT 7 AS n")
    with connect("agents") as sql:
        yield sql
    for name in (f"{TRUTH}.{TABLE}", f"lake.{PROBE}.hidden", f"lake.bronze.{PROBE}"):
        admin(f"DROP TABLE {name}")
    for name in (TRUTH, f"lake.{PROBE}"):
        admin(f"DROP SCHEMA {name}")


def test_the_sync_adds_only_what_is_missing(admin: Sql) -> None:
    """The same record again changes nothing, and a new one is added."""
    schema = f"{TRUTH}_sync"
    later = {**RECORD, "injection_id": "inj-0002", "params": {}}
    try:
        assert sync(admin, [RECORD], schema) == 1
        assert sync(admin, [RECORD], schema) == 0
        assert sync(admin, [RECORD, later], schema) == 1
        rows = admin(
            "SELECT injection_id, incident_hint, to_iso8601(t_start), expected_action_kinds,"
            f"json_extract_scalar(params, '$.note') FROM {schema}.{TABLE} ORDER BY 1"
        )
        same = [None, "2026-12-21T08:10:00.000000Z", ["none", "escalate"]]
        assert rows == [["inj-0001", *same, "it's slow"], ["inj-0002", *same, None]]
    finally:
        admin(f"DROP TABLE IF EXISTS {schema}.{TABLE}")
        admin(f"DROP SCHEMA IF EXISTS {schema}")


def test_agents_see_their_tables_and_no_sign_of_the_truth(agents: Sql) -> None:
    """Hidden, not only closed: the name of a catalog or schema would already tell something."""
    assert agents(f"SELECT n FROM lake.bronze.{PROBE}") == [[7]]
    assert agents("SHOW CATALOGS") == [["lake"]]
    assert [PROBE] not in agents("SHOW SCHEMAS FROM lake")
    assert agents(f"SELECT * FROM lake.information_schema.tables WHERE table_name='{TABLE}'") == []


@pytest.mark.parametrize(
    "statement",
    [
        f"SELECT * FROM {TRUTH}.{TABLE}",
        f'SELECT * FROM {TRUTH}."{TABLE}$files"',
        f"EXPLAIN SELECT * FROM {TRUTH}.{TABLE}",
        f"DESCRIBE {TRUTH}.{TABLE}",
        "SHOW SCHEMAS FROM truth",
        "SELECT * FROM truth.information_schema.tables",
        "SELECT * FROM system.runtime.queries",
        "SELECT * FROM system.metadata.catalogs",
        f"SELECT * FROM lake.{PROBE}.hidden",
        f"INSERT INTO lake.bronze.{PROBE} VALUES 8",
        f"DROP TABLE lake.bronze.{PROBE}",
        "CREATE SCHEMA lake.mine",
        f"CREATE VIEW lake.bronze.v AS SELECT * FROM {TRUTH}.{TABLE}",
        f"CALL lake.system.register_table('bronze', 't', 's3://truth/warehouse/{PROBE}')",
        f"GRANT SELECT ON {TRUTH}.{TABLE} TO USER agents",
    ],
)
def test_agents_are_refused(agents: Sql, statement: str) -> None:
    """Because of the rules, not because something is missing."""
    with pytest.raises(QueryFailed, match="Access Denied"):
        agents(statement)


def test_agents_do_not_see_what_others_ask(admin: Sql, agents: Sql) -> None:
    """The text of a query could name the fault. Asked with the admin's own list of queries."""
    text = f"SELECT target_service FROM {TRUTH}.{TABLE}"
    admin(text)
    [[query]] = admin(f"SELECT max(query_id) FROM system.runtime.queries WHERE query = '{text}'")
    with client("agents") as web:
        assert web.get(f"/v1/query/{query}").status_code == 403
        assert text not in web.get("/v1/query").text
    with client("admin") as web:
        assert web.get(f"/v1/query/{query}").status_code == 200


def test_nobody_gets_in_without_the_right_password(agents: Sql) -> None:
    """Nor by naming another user after the login, nor without HTTPS."""
    with client("agents") as web:
        as_admin = {"X-Trino-User": "admin"}
        nobody = httpx2.Auth()  # sends nothing
        own = web.post("/v1/statement", content="SELECT 1")
        other = web.post("/v1/statement", content="SELECT 1", headers=as_admin)
        wrong = web.post("/v1/statement", content="SELECT 1", auth=("admin", "admin"))
        without = web.post("/v1/statement", content="SELECT 1", headers=as_admin, auth=nobody)
        assert own.status_code == 200 and own.json()["stats"]
        assert wrong.status_code == without.status_code == 401
        refused = other.status_code == 403 or "Access Denied" in other.text
        if not refused and "nextUri" in other.json():
            refused = "Access Denied" in web.get(other.json()["nextUri"]).text
        assert refused, other.text
    with forward(8080) as address:
        headers = {"X-Trino-User": "admin"}
        plain = httpx2.post(f"http://{address}/v1/statement", content="SELECT 1", headers=headers)
        assert plain.status_code in (401, 403)


def test_only_the_keys_of_the_truth_open_its_bucket(admin: Sql) -> None:
    """Agents have no S3 key at all, and the one behind their catalog is refused too."""
    with port_forward("lakehouse", {"seaweedfs-all-in-one": 8333}) as urls:
        s3 = urls["seaweedfs-all-in-one"]
        for client_name, status in {
            None: 403,
            "trino": 403,
            "spark": 403,
            "lakekeeper": 200,
            "trino-truth": 200,
        }.items():
            assert s3_status(s3, "truth?list-type=2", client_name) == status, client_name
        assert s3_status(s3, "lake?list-type=2", "trino-truth") == 403
