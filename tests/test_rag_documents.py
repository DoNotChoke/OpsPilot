"""The runbooks, the questions about them, and how texts are cut into pieces."""

import json
import re
from dataclasses import replace
from pathlib import Path

import pytest
import yaml
from hypothesis import given
from hypothesis import strategies as st

from services.action_mcp.allowlist import DEPLOYMENTS
from services.rag_mcp.documents import MAX_WORDS, incident, pack, runbooks, split

ROOT = Path(__file__).resolve().parents[1]
RUNBOOKS = {document.id: document for document in runbooks(ROOT / "docs/runbooks")}
QUESTIONS = yaml.safe_load((ROOT / "evals/rag_questions.yaml").read_text())
FAULTS = {  # of contracts/rca_report.schema.json
    "bad_deploy": "bad-deploy",
    "cache_failure": "cache-failure",
    "cpu_saturation": "cpu-saturation",
    "crashloop": "crash-loop",
    "dependency_down": "dependency-down",
    "dns_failure": "dns-failure",
    "error_rate": "high-error-rate",
    "kafka_lag": "kafka-lag",
    "latency": "network-latency",
    "oom": "out-of-memory",
}


def test_every_fault_type_has_a_runbook() -> None:
    """An agent that found the fault type also finds how to fix it."""
    schema = json.loads((ROOT / "contracts/rca_report.schema.json").read_text())
    types = set(schema["$defs"]["fault_type"]["enum"]) - {"none"}
    assert set(FAULTS) == types
    assert set(FAULTS.values()) <= set(RUNBOOKS)


@pytest.mark.parametrize("name", RUNBOOKS)
def test_runbooks_do_not_give_an_incident_away(name: str) -> None:
    """They describe kinds of faults; the evals would be worthless with the answers in them."""
    text = RUNBOOKS[name].text
    words = (*DEPLOYMENTS, "chaos", "inject(ed)?", "flagd", "scenario", "truth", r"S\d\d")
    assert not re.findall(rf"\b({'|'.join(words)})\b", text, re.IGNORECASE)
    assert not re.findall(r"\b[a-z]+[A-Z]\w*", text)  # the shop's flags look like this


@pytest.mark.parametrize("name", RUNBOOKS)
def test_runbooks_have_the_same_sections(name: str) -> None:
    """Short, and always in the same order."""
    sections = re.findall(r"^## (.*)$", RUNBOOKS[name].text, re.MULTILINE)
    assert sections == ["Symptoms", "Check", "Fix", "Verify"]
    assert len(RUNBOOKS[name].text.split()) < 250


def test_the_twenty_questions_ask_for_runbooks_that_exist() -> None:
    """A wrong name would count as a miss of the search."""
    assert len({question["question"] for question in QUESTIONS}) == 20
    assert {question["expect"] for question in QUESTIONS} == set(RUNBOOKS)


def test_a_text_is_cut_at_its_headings() -> None:
    """Each piece says what it is about, since it is searched alone."""
    title, pieces = split("# Crash\n\nIt stops.\n\n## Fix\n- one\n- two\n\nmore\n\n## Empty\n")
    assert title == "Crash"
    assert pieces == ["Crash\nIt stops.", "Crash: Fix\n- one\n- two\nmore"]


def test_a_text_without_headings_is_one_piece() -> None:
    """Not everything is a runbook."""
    assert split("just words") == ("", ["just words"])


@given(st.lists(st.lists(st.integers(1, 300), min_size=1, max_size=5), max_size=8))
def test_packing_keeps_every_line_and_the_limit(sizes: list[list[int]]) -> None:
    """Only a line that is too long by itself makes a part too long."""
    lines = [[" ".join(["word"] * size) for size in block] for block in sizes]
    parts = pack(["\n".join(block) for block in lines])
    assert "\n".join(parts).splitlines() == [line for block in lines for line in block]
    assert all(len(part.split()) <= MAX_WORDS or "\n" not in part for part in parts)


def test_the_digest_changes_with_the_content_only() -> None:
    """It decides whether a document is indexed again."""
    first = incident("i-1", "slow", "network", "none")
    assert first.digest == incident("i-1", "slow", "network", "none").digest
    assert first.digest != incident("i-1", "slow", "network", "restart").digest
    assert first.digest != replace(first, pieces=("other",)).digest
