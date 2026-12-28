"""The truth on the real cluster: who tries to read it as an agent gets nothing (P2-04)."""

import uuid
from collections.abc import Iterator
from datetime import date

import httpx2
import pytest

from lakehouse.trino import QueryFailed, Sql, client, connect, forward, run
from target.truth_sync import TABLE, replace, sync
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


def test_generated_truth_is_replaced_and_real_truth_stays(admin: Sql) -> None:
    """Only generated records of the days that were made again go away."""
    schema = f"{TRUTH}_replace"
    made = [
        {**RECORD, "injection_id": f"gen-{n}", "t_start": f"2026-10-0{n}T23:59:59Z",
         "t_end": f"2026-10-0{n + 1}T00:10:00Z"} for n in (1, 2, 3)
    ]  # fmt: skip
    again = {**made[1], "injection_id": "gen-2-new"}
    try:
        sync(admin, [{**made[1], "injection_id": "inj-9"}, *made], schema)
        replace(admin, [again], "gen-", date(2026, 10, 2), date(2026, 10, 3), schema)
        rows = admin(f"SELECT injection_id FROM {schema}.{TABLE} ORDER BY 1")
        assert rows == [["gen-1"], ["gen-2-new"], ["gen-3"], ["inj-9"]]
    finally:
        admin(f"DROP TABLE IF EXISTS {schema}.{TABLE}")
        admin(f"DROP SCHEMA IF EXISTS {schema}")


def test_agents_see_their_tables_and_no_sign_of_the_truth(agents: Sql) -> None:
    """Trino shows `system` to everybody, but nothing in it."""
    assert agents(f"SELECT n FROM lake.bronze.{PROBE}") == [[7]]
    assert agents("SHOW CATALOGS") == [["lake"], ["system"]]
    assert agents("SHOW SCHEMAS FROM system") == []
    assert [PROBE] not in agents("SHOW SCHEMAS FROM lake")
    assert agents(f"SELECT * FROM lake.information_schema.tables WHERE table_name='{TABLE}'") == []


@pytest.mark.parametrize(
    "statement",
    [
        f"SELECT * FROM {TRUTH}.{TABLE}",
        f'SELECT * FROM {TRUTH}."{TABLE}$files"',
        f"EXPLAIN SELECT * FROM {TRUTH}.{TABLE}",
        f"DESCRIBE {TRUTH}.{TABLE}",
        f"SHOW STATS FOR {TRUTH}.{TABLE}",
        f"SHOW CREATE TABLE {TRUTH}.{TABLE}",
        f"EXECUTE IMMEDIATE 'SELECT * FROM {TRUTH}.{TABLE}'",
        f"SELECT * FROM TABLE(truth.system.table_changes('{PROBE}', '{TABLE}', 1, 2))",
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


def test_nobody_gets_in_without_the_right_password() -> None:
    """Nor without HTTPS, where the name alone would be believed."""
    as_admin = {"X-Trino-User": "admin"}
    with client("agents") as web:
        for login in (httpx2.Auth(), ("admin", "admin")):  # the first sends nothing
            answer = web.post("/v1/statement", content="SELECT 1", headers=as_admin, auth=login)
            assert answer.status_code == 401
    with forward(8080) as address:
        plain = httpx2.post(f"http://{address}/v1/statement", content="SELECT 1", headers=as_admin)
        assert plain.status_code in (401, 403)


@pytest.mark.parametrize(
    ("statement", "headers"),
    [
        ("SELECT 1", {"X-Trino-User": "admin"}),
        ("SELECT 1", {"X-Trino-User": "admin", "X-Trino-Original-User": "agents"}),
        (
            "SET SESSION AUTHORIZATION admin",
            {"X-Trino-Client-Capabilities": "SESSION_AUTHORIZATION"},
        ),
    ],
)
def test_agents_cannot_act_as_admin(statement: str, headers: dict[str, str]) -> None:
    """Logged in as itself, then asking to be somebody else."""
    with client("agents") as web:
        web.headers.update(headers)
        with pytest.raises(QueryFailed, match=r"Access Denied.*(impersonate|cannot become)"):
            run(web, statement)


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
