"""The harness as the SRE (PROJECT §8.3): approves only what the scenario expects."""

from collections.abc import Callable, Collection
from typing import Any

from pydantic import BaseModel, ConfigDict

from services.action_mcp.allowlist import NotAllowedError, check


class Stored(BaseModel):
    """A proposal as action-mcp keeps it. Applying it does exactly this."""

    model_config = ConfigDict(frozen=True)

    incident_id: str
    action: Any
    risk: str = "high"
    diff: str = ""


class Decision(BaseModel):
    """Yes or no, with the reason for the eval report."""

    model_config = ConfigDict(frozen=True)

    approved: bool
    reason: str


def review(
    call: Any,
    incident_id: str,
    expected_kinds: Collection[str],
    stored: Callable[[str], Stored | None],
) -> Decision:
    """Decide on a paused tool call. What it would do is read from the store, not from the agent."""

    def no(reason: str) -> Decision:
        """Reject."""
        return Decision(approved=False, reason=reason)

    if not isinstance(call, dict) or call.get("name") != "apply_remediation":
        return no("not a call of apply_remediation")
    arguments = call.get("args")
    proposal_id = arguments.get("proposal_id") if isinstance(arguments, dict) else None
    if not isinstance(proposal_id, str):
        return no("the call names no proposal")
    proposal = stored(proposal_id)
    if proposal is None:
        return no(f"there is no proposal {proposal_id}")
    if proposal.incident_id != incident_id:
        return no(f"the proposal belongs to incident {proposal.incident_id}")
    try:  # also refuses every other namespace
        action = check(proposal.action)
    except NotAllowedError as err:
        return no(str(err))
    if action.kind not in expected_kinds:
        return no(f"{action.kind} is not expected; expected: {', '.join(sorted(expected_kinds))}")
    return Decision(approved=True, reason=f"{action.kind} of {action.target.name} is expected")
