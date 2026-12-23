"""The MCP tools. Descriptions are written for the model: they are all it knows."""

import inspect
import logging
import secrets
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Annotated, Any, Literal, Protocol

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
    DeploymentName,
    NotAllowedError,
    Risk,
    check,
)
from services.action_mcp.changes import Cluster, apply, dry_run
from services.action_mcp.slo import Metrics, Sleep, verify
from services.action_mcp.store import Event, Proposal, Store, utc
from services.common.http import BackendError

audit_log = logging.getLogger("audit")
logger = logging.getLogger(__name__)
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
    str,
    Field(
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$",  # also a file name
        description="Id of the incident, as given",
    ),
]
ProposalId = Annotated[str, Field(description="proposal_id from propose_remediation")]
Wait = Annotated[
    str, Field(pattern=r"^([1-9]|10)m$", description="Longest time to wait, from 1m to 10m")
]
Markdown = Annotated[
    str, Field(min_length=1, max_length=50_000, description="The whole postmortem in Markdown")
]


class ProposalResult(BaseModel):
    """Answer of propose_remediation; null where the action is refused."""

    allowed: bool
    reason: str
    proposal_id: str | None = None
    expires_at: str | None = None
    risk: Risk | None = None
    dry_run_diff: str | None = None


class ApplyResult(BaseModel):
    """Answer of apply_remediation."""

    status: Literal["applied", "refused"]
    reason: str
    applied_at: str | None = None
    audit_id: str


class SloResult(BaseModel):
    """Answer of verify_slo."""

    service: str
    recovered: bool
    waited_s: int
    problems: list[str]
    metrics: dict[str, float | None]


class TimelineEvent(BaseModel):
    """One call for the incident."""

    ts: str
    tool: str
    outcome: str
    detail: str


class Timeline(BaseModel):
    """Answer of get_incident_timeline."""

    incident_id: str
    events: list[TimelineEvent]


class PostmortemResult(BaseModel):
    """Answer of write_postmortem."""

    uri: str


class Postmortems(Protocol):
    """Where postmortems are kept."""

    def write(self, incident_id: str, markdown: str) -> str:
        """Keep a postmortem; returns its URI."""


@dataclass
class Entry:
    """What the audit log will say about a call."""

    tool: str
    asked: dict[str, Any]
    incident_id: str | None = None
    outcome: str = "ok"
    detail: str = ""
    id: str = field(default_factory=lambda: f"aud-{secrets.token_hex(8)}")

    def end(self, outcome: str, detail: str) -> None:
        """Note the result."""
        self.outcome, self.detail = outcome, detail


def describe(proposal: Proposal) -> str:
    """A proposal in a few words and its diff."""
    action = proposal.action
    params = ", ".join(f"{key}={value}" for key, value in action["params"].items())
    what = f"{action['kind']} {action['target']['name']}" + (f" ({params})" if params else "")
    return f"{what}, risk {proposal.plan.risk}, {proposal.id}\n{proposal.plan.diff}"


def utc_now() -> datetime:
    """The time now."""
    return datetime.now(UTC)


@dataclass(frozen=True)
class Backends:
    """What the tools work with."""

    cluster: Cluster
    prometheus: Metrics
    store: Store
    postmortems: Postmortems


def build_server(
    backends: Backends, clock: Callable[[], datetime] = utc_now, sleep: Sleep | None = None
) -> MCPServer:
    """The action server on the given backends."""
    mcp = MCPServer("action", instructions="Changes to the shop, each after approval by a person.")
    cluster, store = backends.cluster, backends.store
    pause = {"sleep": sleep} if sleep else {}

    @asynccontextmanager
    async def audited(
        tool: str, incident_id: str | None = None, **asked: Any
    ) -> AsyncIterator[Entry]:
        """A span and an audit line for a call, however it ends, and an event of its incident."""
        entry = Entry(tool, asked, incident_id)
        with tracer.start_as_current_span(tool) as span:
            try:
                yield entry
            except BackendError as err:
                entry.end("error", str(err))
                raise ToolError(str(err)) from err
            except BaseException as err:
                entry.end("error", type(err).__name__)
                raise
            finally:
                facts = {"incident_id": entry.incident_id, "outcome": entry.outcome}
                for key, value in (facts | {"audit_id": entry.id}).items():
                    span.set_attribute(f"opspilot.{key}", value or "")
                line = facts | {"tool": tool, "audit_id": entry.id, "detail": entry.detail}
                audit_log.info("audit", extra={**entry.asked, **line})
                if entry.incident_id and tool != "get_incident_timeline":
                    await remember(entry, entry.incident_id)

    async def remember(entry: Entry, incident_id: str) -> None:
        """Add a call to the timeline. The log line exists already, so a failure is not fatal."""
        event = Event(entry.id, incident_id, entry.tool, entry.outcome, entry.detail)
        try:
            await store.record(event)
        except BackendError as err:
            logger.error("%s is missing in the timeline: %s", entry.id, err)

    async def propose_remediation(incident_id: IncidentId, action: Action) -> ProposalResult:
        """Check an action and try it without changing anything.

        rollback: back to an older version, after a bad deploy. scale: 1 to 5 replicas, when load
        is too high. restart: new pods. toggle_flag: turn a feature flag off.
        If allowed is true, show the person dry_run_diff and risk; proposal_id is valid until
        expires_at. If allowed is false, reason says why. If no action fits, do not call this.
        """
        async with audited("propose_remediation", incident_id, action=action) as entry:
            try:
                allowed = check(action)
                plan = await dry_run(cluster, allowed, clock())
            except NotAllowedError as err:
                entry.end("refused", str(err))
                return ProposalResult(allowed=False, reason=str(err))
            kept = allowed.model_dump(exclude_none=True)  # as in the contract
            proposal = Proposal(incident_id=incident_id, action=kept, plan=plan)
            expires = await store.save(proposal)
            entry.end("proposed", describe(proposal))
            return ProposalResult(
                allowed=True,
                reason="Allowed. Nothing has changed yet: this waits for approval.",
                proposal_id=proposal.id,
                expires_at=utc(expires),
                risk=plan.risk,
                dry_run_diff=plan.diff,
            )

    async def apply_remediation(proposal_id: ProposalId) -> ApplyResult:
        """Make the change of a proposal. A person must approve this call first.

        A proposal works once, within 15 minutes. status applied means that Kubernetes accepted
        the change, not that the service has recovered: call verify_slo next. If status is
        refused, nothing has changed and reason says why.
        """
        async with audited("apply_remediation", proposal_id=proposal_id) as entry:
            try:
                proposal = await store.claim(proposal_id)
                entry.incident_id = proposal.incident_id
                await apply(cluster, proposal.plan)
            except NotAllowedError as err:
                entry.end("refused", f"{proposal_id}: {err}")
                return ApplyResult(status="refused", reason=str(err), audit_id=entry.id)
            entry.end("applied", describe(proposal))
            return ApplyResult(
                status="applied",
                reason="Kubernetes accepted the change. Check the result with verify_slo.",
                applied_at=utc(clock()),
                audit_id=entry.id,
            )

    async def verify_slo(
        incident_id: IncidentId, service: DeploymentName, wait: Wait = "5m"
    ) -> SloResult:
        """Wait until a service has recovered, and say whether it did.

        Returns as soon as its pods run the current version and its requests have been fast and
        without errors for half a minute. After a fix this takes one to four minutes, because
        metrics cover the last minute and flags need up to a minute to arrive. If recovered is
        false after the wait, problems says what is still wrong.
        """
        asked = {"service": service, "wait": wait}
        async with audited("verify_slo", incident_id, **asked) as entry:
            seconds = 60 * int(wait.removesuffix("m"))
            seen = await verify(cluster, backends.prometheus, service, seconds, **pause)
            outcome = "recovered" if seen.recovered else "not_recovered"
            detail = "; ".join([f"{service} after {seen.waited_s} s", *seen.problems])
            entry.end(outcome, detail)
            return SloResult(
                service=service,
                recovered=seen.recovered,
                waited_s=seen.waited_s,
                problems=seen.problems,
                metrics=seen.metrics,
            )

    async def get_incident_timeline(incident_id: IncidentId) -> Timeline:
        """What was proposed, applied and verified for an incident, oldest first, in UTC.

        It holds only the calls to these tools. An empty list means that nothing was tried.
        """
        async with audited("get_incident_timeline", incident_id):
            found = await store.events(incident_id)
            events = [
                TimelineEvent(ts=e.ts, tool=e.tool, outcome=e.outcome, detail=e.detail)
                for e in found
            ]
            return Timeline(incident_id=incident_id, events=events)

    async def write_postmortem(incident_id: IncidentId, markdown: Markdown) -> PostmortemResult:
        """Store the postmortem of an incident. Writing again replaces the earlier text."""
        size = {"characters": len(markdown)}
        async with audited("write_postmortem", incident_id, **size) as entry:
            uri = backends.postmortems.write(incident_id, markdown)
            entry.end("written", uri)
            return PostmortemResult(uri=uri)

    for tool, hints in (
        (propose_remediation, {"read_only_hint": False, "destructive_hint": False}),
        (apply_remediation, {"read_only_hint": False, "destructive_hint": True}),
        (verify_slo, {"read_only_hint": True}),
        (get_incident_timeline, {"read_only_hint": True}),
        (write_postmortem, {"read_only_hint": False, "destructive_hint": False}),
    ):
        annotations = ToolAnnotations(open_world_hint=False, **hints)
        mcp.add_tool(tool, description=inspect.getdoc(tool), annotations=annotations)
    return mcp
