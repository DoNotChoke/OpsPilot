"""The MCP tools. Descriptions are written for the model: they are all it knows."""

import inspect
import logging
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Annotated, Any

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from opentelemetry import trace
from pydantic import BaseModel, Field, WithJsonSchema

from services.action_mcp.allowlist import (
    DEPLOYMENTS,
    FLAG_MAP,
    MAX_REPLICAS,
    NAMESPACE,
    NotAllowedError,
    Risk,
    check,
)
from services.action_mcp.changes import Cluster, dry_run
from services.action_mcp.proposals import Proposal, ProposalStore
from services.common.http import BackendError

audit_log = logging.getLogger("audit")
tracer = trace.get_tracer(__name__)

# Only tells the model what to send. Every value reaches the allowlist, so that a refusal has a
# reason and an audit line.
ACTION_SCHEMA = {
    "type": "object",
    "required": ["kind", "target", "params"],
    "properties": {
        "kind": {"type": "string", "enum": ["rollback", "scale", "restart", "toggle_flag"]},
        "target": {
            "type": "object",
            "required": ["namespace", "kind", "name"],
            "properties": {
                "namespace": {"type": "string", "enum": [NAMESPACE]},
                "kind": {
                    "type": "string",
                    "enum": ["Deployment", "ConfigMap"],
                    "description": "ConfigMap only for toggle_flag",
                },
                "name": {
                    "type": "string",
                    "enum": [*DEPLOYMENTS, FLAG_MAP],
                    "description": f"{FLAG_MAP} only for toggle_flag",
                },
            },
        },
        "params": {
            "type": "object",
            "description": "Only the fields of the kind; {} for restart",
            "properties": {
                "replicas": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": MAX_REPLICAS,
                    "description": "scale",
                },
                "revision": {
                    "type": "integer",
                    "minimum": 1,
                    "description": "rollback; leave out for the previous version",
                },
                "flag": {"type": "string", "description": "toggle_flag, e.g. paymentFailure"},
                "value": {"type": "string", "enum": ["off"], "description": "toggle_flag"},
            },
        },
    },
}
Action = Annotated[dict[str, Any], WithJsonSchema(ACTION_SCHEMA)]
IncidentId = Annotated[
    str, Field(pattern=r"^[A-Za-z0-9._-]{1,64}$", description="Id of the incident, as given")
]


class ProposalResult(BaseModel):
    """Answer of propose_remediation; null where the action is refused."""

    allowed: bool
    reason: str
    proposal_id: str | None = None
    expires_at: str | None = None
    risk: Risk | None = None
    dry_run_diff: str | None = None


def audit(tool: str, outcome: str, **fields: Any) -> None:
    """One log line per call, and the same facts on the span."""
    span = trace.get_current_span()
    for key in ("incident_id", "proposal_id"):
        if fields.get(key):
            span.set_attribute(f"opspilot.{key}", fields[key])
    span.set_attribute("opspilot.outcome", outcome)
    audit_log.info("audit", extra={"tool": tool, "outcome": outcome, **fields})


def utc_now() -> datetime:
    """The time now."""
    return datetime.now(UTC)


def build_server(
    cluster: Cluster, store: ProposalStore, clock: Callable[[], datetime] = utc_now
) -> MCPServer:
    """The action server on a cluster and a store."""
    mcp = MCPServer("action", instructions="Changes to the shop, each after approval by a person.")

    async def propose_remediation(incident_id: IncidentId, action: Action) -> ProposalResult:
        """Check an action and try it without changing anything.

        rollback: back to an older version, after a bad deploy. scale: 1 to 5 replicas, when load
        is too high. restart: new pods. toggle_flag: turn a feature flag off.
        If allowed is true, show the person dry_run_diff and risk; proposal_id is valid until
        expires_at. If allowed is false, reason says why. If no action fits, do not call this.
        """
        name = "propose_remediation"
        call = {"incident_id": incident_id, "action": action}
        with tracer.start_as_current_span(name):
            try:
                allowed = check(action)
                plan = await dry_run(cluster, allowed, clock())
                kept = allowed.model_dump(exclude_none=True)  # as in the contract
                proposal = Proposal(incident_id=incident_id, action=kept, plan=plan)
                expires = await store.save(proposal)
            except NotAllowedError as err:
                audit(name, "refused", **call, reason=str(err))
                return ProposalResult(allowed=False, reason=str(err))
            except BackendError as err:
                audit(name, "error", **call, reason=str(err))
                raise ToolError(str(err)) from err
            audit(name, "proposed", **call, proposal_id=proposal.id, diff=plan.diff)
            return ProposalResult(
                allowed=True,
                reason="Allowed. Nothing has changed yet: this waits for approval.",
                proposal_id=proposal.id,
                expires_at=expires.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                risk=plan.risk,
                dry_run_diff=plan.diff,
            )

    harmless = ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=False)
    mcp.add_tool(
        propose_remediation,
        description=inspect.getdoc(propose_remediation),
        annotations=harmless,
    )
    return mcp
