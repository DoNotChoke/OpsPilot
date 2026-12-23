"""The action tools through a real MCP client, in process, with fake backends."""

import json
import logging
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator
from mcp import Client

from services.action_mcp.postmortems import PostmortemFiles
from services.action_mcp.store import PostgresStore
from services.action_mcp.tools import ACTION_SCHEMA, Backends, build_server
from services.common.http import BackendError
from tests.action_shop import APPS, FakeCluster, FakeMetrics, FakeStore, action

CONTRACTS = Path(__file__).resolve().parents[1] / "contracts"


async def call(backends: Backends, tool: str, **arguments: Any) -> Any:
    """Call a tool; waiting takes no time."""
    async with Client(build_server(backends, sleep=no_sleep)) as client:
        return await client.call_tool(tool, arguments)


async def no_sleep(_: float) -> None:
    """Return at once."""


async def propose(
    cluster: FakeCluster, store: FakeStore, asked: Any, incident: str = "inc-1"
) -> Any:
    """Call propose_remediation."""
    backends = shop(cluster, store)
    return await call(backends, "propose_remediation", incident_id=incident, action=asked)


def shop(
    cluster: FakeCluster | None = None,
    store: FakeStore | None = None,
    metrics: FakeMetrics | None = None,
    directory: Path = Path("/nowhere"),
) -> Backends:
    """Fake backends; those not given are healthy."""
    return Backends(
        cluster=cluster or FakeCluster(),
        prometheus=metrics or FakeMetrics(),
        store=store or FakeStore(),
        postmortems=PostmortemFiles(directory),
    )


def valid(result: Any, contract: str = "proposal_result") -> Any:
    """The answer, checked against its contract."""
    assert not result.is_error, result.content
    schema = json.loads((CONTRACTS / f"{contract}.schema.json").read_text())
    Draft202012Validator(schema).validate(result.structured_content)
    return result.structured_content


def audits(caplog: pytest.LogCaptureFixture) -> list[dict[str, Any]]:
    """The audit lines so far."""
    return [vars(record) for record in caplog.records if record.name == "audit"]


async def test_an_allowed_action_is_stored_with_its_patch(caplog: pytest.LogCaptureFixture) -> None:
    """The answer, the store and the audit log agree."""
    caplog.set_level(logging.INFO)
    store = FakeStore()
    asked = action("scale", "currency", replicas=3)
    answer = valid(await propose(FakeCluster(), store, asked))
    assert answer["allowed"] and answer["risk"] == "low"
    assert answer["expires_at"] == "2026-12-24T09:15:00Z"
    assert answer["dry_run_diff"] == "-spec.replicas: 2\n+spec.replicas: 3"
    [saved] = store.saved
    assert (saved.id, saved.incident_id, saved.action) == (answer["proposal_id"], "inc-1", asked)
    assert saved.plan.patch[-1] == {"op": "replace", "path": "/spec/replicas", "value": 3}
    [line] = audits(caplog)
    assert line["outcome"] == "proposed"
    assert saved.id in line["detail"] and "scale currency (replicas=3)" in line["detail"]


@pytest.mark.parametrize(
    "asked",
    [
        action("delete", "currency"),
        action("restart", "astronomy-db"),
        action("rollback", "payment"),
        {},
        {"kind": ["exec"]},
    ],
)
async def test_a_refused_action_is_answered_audited_and_not_stored(
    asked: Any, caplog: pytest.LogCaptureFixture
) -> None:
    """A refusal is an answer, not an error, and leaves no proposal."""
    caplog.set_level(logging.INFO)
    store = FakeStore()
    answer = valid(await propose(FakeCluster(), store, asked))
    assert not answer["allowed"]
    assert store.saved == []
    [line] = audits(caplog)
    assert (line["outcome"], line["action"]) == ("refused", asked)
    assert line["detail"] == answer["reason"]


async def test_missing_objects_and_conflicts_are_refusals() -> None:
    """The model can do something about both."""
    gone = valid(await propose(FakeCluster(), FakeStore(), action("restart", "shipping")))
    assert "shipping does not exist" in gone["reason"]
    cluster = FakeCluster()
    cluster.fails = BackendError("Kubernetes answered with status 422", 422)
    assert (
        "refuses"
        in valid(await propose(cluster, FakeStore(), action("restart", "currency")))["reason"]
    )


async def test_failures_give_no_proposal(caplog: pytest.LogCaptureFixture) -> None:
    """Without a dry run or without a store there is nothing to approve."""
    caplog.set_level(logging.INFO)
    cluster, store = FakeCluster(), FakeStore()
    cluster.fails = BackendError("Kubernetes answered with status 403", 403)
    assert (await propose(cluster, store, action("restart", "currency"))).is_error
    store.down = True
    assert (await propose(FakeCluster(), store, action("restart", "currency"))).is_error
    assert [line["outcome"] for line in audits(caplog)] == ["error", "error"]


async def test_an_incident_id_is_a_plain_name() -> None:
    """It ends up in logs, spans and the database."""
    result = await propose(FakeCluster(), FakeStore(), action("restart", "currency"), "x y\n")
    assert result.is_error


async def test_the_model_sees_the_limits_and_which_tool_changes_something() -> None:
    """The schema names the kinds and targets; only one tool is destructive."""
    async with Client(build_server(shop())) as client:
        tools = {tool.name: tool for tool in (await client.list_tools()).tools}
    properties = tools["propose_remediation"].input_schema["properties"]
    assert properties["action"]["properties"] == ACTION_SCHEMA["properties"]
    hints = {name: tool.annotations for name, tool in tools.items()}
    assert [n for n, hint in hints.items() if hint and hint.destructive_hint] == [
        "apply_remediation"
    ]
    assert {n for n, hint in hints.items() if hint and hint.read_only_hint} == {
        "verify_slo",
        "get_incident_timeline",
    }
    check = Draft202012Validator(ACTION_SCHEMA)
    assert check.is_valid(action("toggle_flag", "flagd-config", flag="adHighCpu", value="off"))
    assert not check.is_valid(action("delete", "currency"))


async def proposed(backends: Backends, asked: Any) -> str:
    """Id of a new proposal."""
    result = await call(backends, "propose_remediation", incident_id="inc-1", action=asked)
    return str(valid(result)["proposal_id"])


async def test_a_proposal_is_applied_once(caplog: pytest.LogCaptureFixture) -> None:
    """The second call changes nothing."""
    caplog.set_level(logging.INFO)
    cluster, store = FakeCluster(), FakeStore()
    backends = shop(cluster, store)
    proposal_id = await proposed(backends, action("scale", "currency", replicas=3))
    first, second = [
        valid(await call(backends, "apply_remediation", proposal_id=proposal_id), "apply_result")
        for _ in range(2)
    ]
    assert (first["status"], second["status"]) == ("applied", "refused")
    assert cluster.objects[f"{APPS}/deployments/currency"]["spec"]["replicas"] == 3
    real = [query for method, _, query in cluster.requests if method == "PATCH"]
    assert real == [{"dryRun": "All", "fieldManager": "action-mcp"}, {"fieldManager": "action-mcp"}]
    lines = audits(caplog)
    assert [line["outcome"] for line in lines] == ["proposed", "applied", "refused"]
    assert [line["audit_id"] for line in lines[1:]] == [first["audit_id"], second["audit_id"]]
    assert lines[1]["incident_id"] == "inc-1"


async def test_a_change_in_between_stops_the_proposal() -> None:
    """Someone else scaled; the approved diff is no longer true."""
    cluster = FakeCluster()
    backends = shop(cluster)
    proposal_id = await proposed(backends, action("rollback", "currency"))
    cluster.objects[f"{APPS}/deployments/currency"]["metadata"]["generation"] = 8
    answer = await call(backends, "apply_remediation", proposal_id=proposal_id)
    assert "has changed since" in valid(answer, "apply_result")["reason"]
    assert cluster.requests[-1][2] == {"fieldManager": "action-mcp"}


@pytest.mark.parametrize("proposal_id", ["prop-0000000000000000", "", "x' OR 1=1 --"])
async def test_an_unknown_proposal_changes_nothing(
    proposal_id: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Refused before the cluster is asked, and audited."""
    caplog.set_level(logging.INFO)
    cluster = FakeCluster()
    answer = await call(shop(cluster), "apply_remediation", proposal_id=proposal_id)
    assert valid(answer, "apply_result")["status"] == "refused"
    assert cluster.requests == []
    [line] = audits(caplog)
    assert (line["outcome"], line["proposal_id"]) == ("refused", proposal_id)


async def test_a_lost_answer_is_not_reported_as_unchanged() -> None:
    """After a timeout nobody knows; the proposal stays used."""
    cluster, store = FakeCluster(), FakeStore()
    backends = shop(cluster, store)
    proposal_id = await proposed(backends, action("restart", "currency"))
    cluster.fails = BackendError("Kubernetes did not answer: ReadTimeout")
    result = await call(backends, "apply_remediation", proposal_id=proposal_id)
    assert result.is_error and "may or may not" in result.content[0].text
    assert store.used == {proposal_id}


async def test_without_the_store_nothing_is_applied() -> None:
    """The proposal cannot be marked as used, so the patch is not sent."""
    cluster, store = FakeCluster(), FakeStore()
    backends = shop(cluster, store)
    proposal_id = await proposed(backends, action("restart", "currency"))
    store.down, before = True, len(cluster.requests)
    assert (await call(backends, "apply_remediation", proposal_id=proposal_id)).is_error
    assert len(cluster.requests) == before


async def test_verify_slo_answers_yes_or_says_what_is_wrong() -> None:
    """Both answers match the contract."""
    arguments = {"incident_id": "inc-1", "service": "currency", "wait": "1m"}
    good = valid(await call(shop(), "verify_slo", **arguments), "slo_result")
    assert good["recovered"] and good["waited_s"] == 60
    slow = shop(metrics=FakeMetrics(p99_ms=800))
    bad = valid(await call(slow, "verify_slo", **arguments), "slo_result")
    assert not bad["recovered"] and bad["waited_s"] == 60
    assert bad["problems"] == ["p99_ms is 800, limit 500"]


@pytest.mark.parametrize("wrong", [{"service": "flagd"}, {"wait": "3h"}, {"wait": "0m"}])
async def test_verify_slo_refuses_other_targets_and_waits(wrong: dict[str, str]) -> None:
    """The account cannot read them, and a call must end."""
    arguments = {"incident_id": "inc-1", "service": "currency"} | wrong
    assert (await call(shop(), "verify_slo", **arguments)).is_error


async def test_the_timeline_tells_the_incident_in_order(tmp_path: Path) -> None:
    """From refusal to postmortem, without other incidents and without reading itself."""
    backends = shop(directory=tmp_path / "postmortems")
    await call(
        backends, "propose_remediation", incident_id="inc-1", action=action("delete", "currency")
    )
    await call(
        backends, "propose_remediation", incident_id="inc-2", action=action("restart", "currency")
    )
    proposal_id = await proposed(backends, action("rollback", "currency"))
    await call(backends, "apply_remediation", proposal_id=proposal_id)
    await call(backends, "verify_slo", incident_id="inc-1", service="currency")
    text = "# Incident\n\nÜmlaut, 😀"
    written = await call(backends, "write_postmortem", incident_id="inc-1", markdown=text)
    uri = valid(written, "postmortem_result")["uri"]
    assert Path(uri.removeprefix("file://")).read_text(encoding="utf-8") == text
    for _ in range(2):
        answer = await call(backends, "get_incident_timeline", incident_id="inc-1")
    events = valid(answer, "incident_timeline")["events"]
    outcomes = ["refused", "proposed", "applied", "recovered", "written"]
    assert [event["outcome"] for event in events] == outcomes
    assert "rollback currency, risk medium" in events[2]["detail"]
    assert "secret-of" not in json.dumps(events)


@pytest.mark.parametrize("incident", ["../../etc/x", "..", ".hidden", "a/b", ""])
async def test_a_postmortem_stays_in_its_directory(incident: str, tmp_path: Path) -> None:
    """The incident id becomes a file name."""
    backends = shop(directory=tmp_path)
    result = await call(backends, "write_postmortem", incident_id=incident, markdown="x")
    assert result.is_error
    assert list(tmp_path.rglob("*")) == []


async def test_an_unwritable_volume_is_an_error(tmp_path: Path) -> None:
    """Not a URI of a file that does not exist."""
    (tmp_path / "file").write_text("")
    backends = shop(directory=tmp_path / "file")
    assert (await call(backends, "write_postmortem", incident_id="i", markdown="x")).is_error


async def test_a_dead_database_is_named_without_its_password() -> None:
    """The error reaches the model."""
    store = PostgresStore("postgres://action_mcp:hunter2@127.0.0.1:1/action_mcp")
    with pytest.raises(BackendError, match="Postgres failed") as error:
        await store.claim("prop-0")
    assert "hunter2" not in str(error.value)
