"""The JSON schemas in contracts/: what they accept, what they refuse, and that they agree."""

import copy
import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[1]
SCHEMAS = {
    path.name.removesuffix(".schema.json"): json.loads(path.read_text())
    for path in (ROOT / "contracts").glob("*.schema.json")
}

HEALTH: dict[str, Any] = {
    "service": "payment",
    "window": "15m",
    "rate": 0.25,
    "error_ratio": 0.0,
    "p50_ms": 803.1,
    "p99_ms": 990.0,
    "server_p99_ms": 2.0,
    "restarts": 0,
    "unready_pods": 0,
    "cpu_saturation": None,
    "memory_saturation": 0.4,
    "anomaly_score": 0.94,
    "anomaly_signal": "p99_ms",
}
RCA: dict[str, Any] = {
    "incident_id": "inc-20261221-0007",
    "root_cause": {"service": "payment", "fault_type": "latency", "confidence": 0.82},
    "candidates": [{"service": "payment", "score": 0.82}],
    "evidence": [{"type": "metric", "ref": "p99_ms payment 1840", "summary": "slow"}],
    "hypothesis": "The network to payment is slow.",
}
FLAG: dict[str, Any] = {
    "incident_id": "inc-20261221-0007",
    "proposal_id": "prop-1",
    "action": {
        "kind": "toggle_flag",
        "target": {"namespace": "shop", "kind": "ConfigMap", "name": "flagd-config"},
        "params": {"flag": "paymentFailure", "value": "off"},
    },
    "reason": "The flag makes payments fail.",
    "dry_run_diff": "- on\n+ off",
    "risk": "low",
    "requires_approval": True,
}
ESCALATE: dict[str, Any] = {
    "incident_id": "inc-20261221-0007",
    "action": {"kind": "escalate"},
    "reason": "The network is slow; no allowed action fixes it.",
    "risk": "low",
    "requires_approval": False,
}


def valid(schema: str, value: Any) -> bool:
    """Whether a value matches a contract."""
    return bool(Draft202012Validator(SCHEMAS[schema]).is_valid(value))


def changed(value: dict[str, Any], path: str, new: Any) -> dict[str, Any]:
    """A copy with one field, addressed as a.b.c, replaced."""
    result = copy.deepcopy(value)
    *parents, last = path.split(".")
    item = result
    for key in parents:
        item = item[key]
    item[last] = new
    return result


def deployment(kind: str, params: dict[str, Any]) -> dict[str, Any]:
    """A proposal that acts on a Deployment."""
    target = {"namespace": "shop", "kind": "Deployment", "name": "currency"}
    return changed(FLAG, "action", {"kind": kind, "target": target, "params": params})


@pytest.mark.parametrize("schema", SCHEMAS.values(), ids=SCHEMAS)
def test_schemas_are_valid_and_described(schema: dict[str, Any]) -> None:
    """Agents and people read the descriptions."""
    Draft202012Validator.check_schema(schema)
    assert schema["description"]


@pytest.mark.parametrize(
    ("schema", "value"),
    [
        ("service_health", HEALTH),
        ("rca_report", RCA),
        ("remediation_proposal", FLAG),
        ("remediation_proposal", ESCALATE),
        ("remediation_proposal", changed(ESCALATE, "action.kind", "none")),
        ("remediation_proposal", deployment("rollback", {})),
        ("remediation_proposal", deployment("scale", {"replicas": 2})),
        ("remediation_proposal", deployment("restart", {})),
    ],
)
def test_good_documents_pass(schema: str, value: dict[str, Any]) -> None:
    """One example per outcome."""
    Draft202012Validator(SCHEMAS[schema]).validate(value)


@pytest.mark.parametrize(
    "value",
    [
        changed(FLAG, "action.kind", "delete"),
        changed(FLAG, "action.target.namespace", "kube-system"),
        changed(FLAG, "requires_approval", False),
        changed(FLAG, "action.params", {}),
        changed(FLAG, "action.target.kind", "Deployment"),
        changed(ESCALATE, "action.target", FLAG["action"]["target"]),
        changed(ESCALATE, "requires_approval", True),
        deployment("scale", {}),
        deployment("scale", {"replicas": 0}),
        deployment("rollback", {"command": "rm"}),
    ],
)
def test_unsafe_or_incomplete_proposals_are_refused(value: dict[str, Any]) -> None:
    """The contract is the first line of defence; action-mcp checks again."""
    assert not valid("remediation_proposal", value)


@pytest.mark.parametrize(
    "value",
    [
        changed(RCA, "root_cause.fault_type", "gremlins"),
        changed(RCA, "root_cause.confidence", 1.2),
        changed(RCA, "evidence", []),
    ],
)
def test_reports_that_cannot_be_scored_are_refused(value: dict[str, Any]) -> None:
    """The scorer needs a known fault type, a confidence and evidence."""
    assert not valid("rca_report", value)


def test_every_scenario_can_be_answered_within_the_contracts() -> None:
    """Truth and agent output share one vocabulary, or scores would be wrong."""
    faults = SCHEMAS["rca_report"]["$defs"]["fault_type"]["enum"]
    kinds = SCHEMAS["remediation_proposal"]["$defs"]["kind"]["enum"]
    for path in (ROOT / "target/scenarios").glob("S*.yaml"):
        scenario = yaml.safe_load(path.read_text())
        assert scenario["fault_type"] in faults, path.name
        assert set(scenario["expected_action_kinds"]) <= set(kinds), path.name
