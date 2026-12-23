"""propose_remediation through a real MCP client, in process, with a fake cluster and store."""

import json
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator
from mcp import Client

from services.action_mcp.proposals import PostgresProposals, Proposal
from services.action_mcp.tools import ACTION_SCHEMA, build_server
from services.common.http import BackendError
from tests.action_shop import FakeCluster, action

CONTRACTS = Path(__file__).resolve().parents[1] / "contracts"
EXPIRES = datetime(2026, 12, 24, 9, 15, tzinfo=UTC)


class FakeStore:
    """Keeps proposals in a list."""

    def __init__(self) -> None:
        """Empty and working."""
        self.saved: list[Proposal] = []
        self.down = False

    async def save(self, proposal: Proposal) -> datetime:
        """Keep it, unless the store is down."""
        if self.down:
            raise BackendError("Postgres failed: OperationalError")
        self.saved.append(proposal)
        return EXPIRES


async def propose(
    cluster: FakeCluster, store: FakeStore, asked: Any, incident: str = "inc-1"
) -> Any:
    """Call the tool."""
    async with Client(build_server(cluster, store)) as client:
        arguments = {"incident_id": incident, "action": asked}
        return await client.call_tool("propose_remediation", arguments)


def valid(result: Any) -> Any:
    """The answer, checked against its contract."""
    assert not result.is_error, result.content
    schema = json.loads((CONTRACTS / "proposal_result.schema.json").read_text())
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
    assert (line["outcome"], line["proposal_id"]) == ("proposed", saved.id)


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
    assert line["reason"] == answer["reason"]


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


async def test_the_model_sees_one_tool_with_the_limits() -> None:
    """The schema names the kinds and targets, and nothing is called read-only."""
    async with Client(build_server(FakeCluster(), FakeStore())) as client:
        [tool] = (await client.list_tools()).tools
    assert tool.input_schema["properties"]["action"]["properties"] == ACTION_SCHEMA["properties"]
    assert tool.annotations is not None and tool.annotations.read_only_hint is False
    assert tool.description and "\n    " not in tool.description
    check = Draft202012Validator(ACTION_SCHEMA)
    assert check.is_valid(action("toggle_flag", "flagd-config", flag="adHighCpu", value="off"))
    assert not check.is_valid(action("delete", "currency"))


async def test_a_dead_database_is_named_without_its_password() -> None:
    """The error reaches the model."""
    store = PostgresProposals("postgres://action_mcp:hunter2@127.0.0.1:1/action_mcp")
    with pytest.raises(BackendError, match="Postgres failed") as error:
        await store.find("prop-0")
    assert "hunter2" not in str(error.value)
