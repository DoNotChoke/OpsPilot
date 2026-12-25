"""Tests for reading what the agents did from a kagent session."""

import json
from datetime import UTC, datetime
from typing import Any

from hypothesis import given
from hypothesis import strategies as st

from evals.trail import answers, last


def event(at: str, *parts: Any, as_text: bool = True) -> dict[str, Any]:
    """One event as kagent stores it: the data is JSON inside a string."""
    data = {"content": {"parts": list(parts), "role": "user"}}
    return {"created_at": at, "data": json.dumps(data) if as_text else data}


def response(agent: str, **found: Any) -> dict[str, Any]:
    """What the commander gets back from an agent."""
    return {"functionResponse": {"name": f"kagent__NS__{agent}", "response": found}}


def test_answers_come_oldest_first_with_agent_and_time() -> None:
    """kagent lists the newest event first."""
    session = [
        event("2026-12-25T02:58:24.621886Z", response("rca_agent", result="second")),
        event("2026-12-25T02:58:15.245812Z", response("triage_agent", result="first")),
    ]
    found = answers(session)
    assert [(a.agent, a.text) for a in found] == [
        ("triage-agent", "first"),
        ("rca-agent", "second"),
    ]
    assert found[1].at == datetime(2026, 12, 25, 2, 58, 24, 621886, UTC)


def test_a_paused_agent_has_not_answered_yet() -> None:
    """While it waits for approval the response has a status but no result."""
    session = [event("2026-12-25T02:58:30Z", response("remediation_agent", status="pending"))]
    assert answers(session) == []


def test_calls_texts_and_other_tools_are_no_answers() -> None:
    """Only responses of agents count."""
    call = {"functionCall": {"name": "kagent__NS__rca_agent", "args": {"request": "x"}}}
    other = {"functionResponse": {"name": "adk_request_confirmation", "response": {"result": "x"}}}
    assert answers([event("2026-12-25T02:58:30Z", {"text": "hi"}, call, other)]) == []


def test_data_may_already_be_decoded() -> None:
    """Not every version of kagent sends a string."""
    session = [event("2026-12-25T02:58:30Z", response("rca_agent", result="x"), as_text=False)]
    assert len(answers(session)) == 1


def test_the_last_answer_of_an_agent_counts() -> None:
    """The commander may ask again after a bad answer."""
    session = [
        event("2026-12-25T02:59:00Z", response("rca_agent", result="better")),
        event("2026-12-25T02:58:00Z", response("rca_agent", result="bad")),
    ]
    found = last(answers(session), "rca-agent")
    assert found is not None and found.text == "better"
    assert last(answers(session), "remediation-agent") is None


JUNK = st.recursive(
    st.none() | st.booleans() | st.integers() | st.text(max_size=5),
    lambda inner: (
        st.lists(inner, max_size=3)
        | st.dictionaries(
            st.sampled_from(["content", "parts", "functionResponse", "name", "response"]), inner
        )
    ),
    max_leaves=12,
)


@given(st.lists(JUNK, max_size=4))
def test_odd_events_are_skipped(data: list[Any]) -> None:
    """A strange session must not end an eval of hours."""
    answers([{"created_at": "2026-12-25T02:58:00Z", "data": item} for item in data])
