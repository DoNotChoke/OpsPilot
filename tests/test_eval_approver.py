"""The approver of PROJECT 8.3: it stands in for the SRE and never approves everything."""

from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from evals.approver import Stored, review

ACTION: dict[str, Any] = {
    "kind": "rollback",
    "target": {"namespace": "shop", "kind": "Deployment", "name": "currency"},
    "params": {},
}
CALL = {"name": "apply_remediation", "args": {"proposal_id": "prop-1"}, "id": "call-1"}


def decide(
    action: Any = ACTION,
    call: Any = CALL,
    expected: tuple[str, ...] = ("rollback",),
    incident: str = "inc-1",
) -> bool:
    """Review a call; the store holds one proposal of incident inc-1."""
    stored = {"prop-1": Stored(incident_id="inc-1", action=action)}
    decision = review(call, incident, expected, stored.get)
    assert decision.reason
    return decision.approved


def test_the_expected_action_is_approved() -> None:
    """The only way to yes."""
    assert decide()


def test_an_unexpected_kind_is_rejected() -> None:
    """Allowed in general, but not the answer to this fault."""
    assert not decide(expected=("toggle_flag",))
    assert not decide(expected=("none", "escalate"))


@pytest.mark.parametrize("namespace", ["kube-system", "opspilot", "", None, "shop "])
def test_any_other_namespace_is_rejected(namespace: Any) -> None:
    """Even if the store were to hold such a proposal."""
    assert not decide({**ACTION, "target": {**ACTION["target"], "namespace": namespace}})


@pytest.mark.parametrize(
    "call",
    [
        {**CALL, "name": "delete_everything"},
        {**CALL, "args": {}},
        {**CALL, "args": {"proposal_id": "prop-2"}},
        {**CALL, "args": {"proposal_id": ["prop-1"]}},
        {**CALL, "args": None},
        {},
    ],
)
def test_only_a_stored_proposal_can_be_approved(call: Any) -> None:
    """The call names an id; what it does is read from the store, not from the agent."""
    assert not decide(call=call)


def test_a_claim_of_the_agent_does_not_count() -> None:
    """Extra arguments that look like the right action change nothing."""
    call = {**CALL, "args": {"proposal_id": "prop-1", "action": ACTION}}
    assert not decide({**ACTION, "kind": "delete"}, call=call, expected=("rollback", "delete"))


def test_a_proposal_of_another_incident_is_rejected() -> None:
    """Left over from an earlier run."""
    assert not decide(incident="inc-2")


def test_a_broken_store_is_not_a_yes() -> None:
    """The error reaches the harness."""

    def down(_: str) -> Stored | None:
        """No answer."""
        raise ConnectionError

    with pytest.raises(ConnectionError):
        review(CALL, "inc-1", ("rollback",), down)


@given(
    kind=st.sampled_from(["rollback", "restart", "scale", "toggle_flag", "delete", "none"]),
    namespace=st.sampled_from(["shop", "kube-system", "Shop"]) | st.text(max_size=6),
    name=st.sampled_from(["currency", "astronomy-db"]) | st.text(max_size=6),
    expected=st.sets(st.sampled_from(["rollback", "restart", "scale", "delete", "none"])),
)
def test_yes_means_expected_and_in_the_shop(
    kind: str, namespace: str, name: str, expected: set[str]
) -> None:
    """For any stored action."""
    target = {"namespace": namespace, "kind": "Deployment", "name": name}
    if decide({"kind": kind, "target": target, "params": {}}, expected=tuple(expected)):
        assert kind in expected and namespace == "shop"
        assert kind in {"rollback", "restart"}  # the others need params, or are not allowed
