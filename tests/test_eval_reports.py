"""Finding the RCAReport in what an agent wrote."""

import json

import pytest

from evals.reports import report_in

REPORT = {"incident_id": "inc-1", "hypothesis": "a } and ``` in the text"}


def block(value: object, language: str = "json") -> str:
    """A fenced block, as the prompt asks for."""
    return f"```{language}\n{json.dumps(value, indent=2)}\n```"


def test_the_report_is_the_block_at_the_end() -> None:
    """Text before it is for people. An earlier block is a draft."""
    text = f"The cause is payment.\n\n{block({'draft': 1})}\n\nFinal:\n{block(REPORT)}\n"
    assert report_in(text) == REPORT


@pytest.mark.parametrize("text", [json.dumps(REPORT), f"\n\n{json.dumps(REPORT)}\n"])
def test_a_bare_report_counts_too(text: str) -> None:
    """The contract is about the content; a missing fence loses nothing."""
    assert report_in(text) == REPORT


@pytest.mark.parametrize(
    "text",
    ["", "No idea.", "```json\n{broken\n```", "```json\n[1, 2]\n```", block(REPORT)[:-30], "42"],
)
def test_no_report_is_none(text: str) -> None:
    """Nothing is repaired: a broken report is a wrong answer (docs/evals.md)."""
    assert report_in(text) is None


def test_a_broken_last_block_is_not_replaced_by_the_draft() -> None:
    """The last word counts."""
    assert report_in(f"{block(REPORT)}\n```json\n{{broken\n```") is None
