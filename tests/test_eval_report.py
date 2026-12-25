"""Tests for the report of an eval."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from evals.models import Attempt, Run, Suspect, Truth
from evals.report import build, markdown, write

START = datetime(2026, 12, 25, 8, 0, tzinfo=UTC)


def report(service: str) -> dict[str, Any]:
    """A valid RCAReport."""
    return {
        "incident_id": "inc-1",
        "root_cause": {"service": service, "fault_type": "latency", "confidence": 0.9},
        "candidates": [{"service": service, "score": 0.9}],
        "evidence": [{"type": "metric", "ref": "x", "summary": "y"}],
        "hypothesis": "z",
    }


def made(scenario: str, number: int = 1, service: str = "payment", **fields: Any) -> Attempt:
    """One attempt whose fault was in payment."""
    truth = Truth(
        injection_id="inj-0001",
        scenario_id=scenario,
        target_service="payment",
        fault_type="latency",
        t_start=START,
        t_end=START + timedelta(minutes=5),
        expected_action_kinds=["none", "escalate"],
    )
    run = Run(truth=truth, t_alert=START + timedelta(seconds=90), report=report(service))
    values: dict[str, Any] = {"run": run, "outcome": "completed", "incident_id": "inc-1"} | fields
    times = {"started": START, "ended": START + timedelta(minutes=9)}
    return Attempt(scenario_id=scenario, number=number, **times, **values)


def test_a_report_has_scenarios_and_total() -> None:
    """The total is over runs, not over scenarios."""
    found = build([made("S01"), made("S01", 2, "checkout"), made("S09")], planned=4)
    assert found["per_scenario"]["S01"]["top1"] == {"value": 0.5, "n": 2}
    assert found["total"]["top1"] == {"value": 2 / 3, "n": 3}
    assert (found["planned"], found["scored"], found["not_scored"]) == (4, 3, 0)
    assert [run["scenario_id"] for run in found["runs"]] == ["S01", "S01", "S09"]
    json.dumps(found)


def test_runs_that_were_not_scored_are_listed_but_do_not_count() -> None:
    """Otherwise a broken tunnel would look like bad agents, or hidden like no problem."""
    broken = made("S09", run=None, error="the model does not answer", outcome="")
    found = build([made("S01"), broken], planned=2)
    assert found["total"]["runs"] == 1 and found["not_scored"] == 1
    text = markdown(found)
    assert "the model does not answer" in text
    assert "1 of 2" in text


def test_the_table_shows_every_run_and_missing_values() -> None:
    """A reader sees that there was no MTTR, not a zero."""
    text = markdown(build([made("S01", outcome="no alert")], planned=1))
    rows = [line for line in text.splitlines() if line.startswith("| S01")]
    assert len(rows) == 3  # results, comparison, run
    assert "no alert" in text and "| - |" in rows[0]


def test_an_empty_eval_still_gives_a_report() -> None:
    """For example when the first run is not over."""
    assert "0 of 3" in markdown(build([], planned=3))


def test_text_of_a_model_cannot_break_the_table() -> None:
    """A reason may contain anything."""
    text = markdown(build([made("S01", reason="a | b\nc")], planned=1))
    assert "a \\| b c" in text


def test_the_files_are_written(tmp_path: Path) -> None:
    """Both forms of the same numbers."""
    write([made("S01")], 1, tmp_path)
    assert json.loads((tmp_path / "report.json").read_text())["scored"] == 1
    assert (tmp_path / "report.md").read_text().startswith("# ")


def test_the_baseline_stands_next_to_the_agents() -> None:
    """On the same runs."""
    guess = [Suspect(service="checkout", score=0.9), Suspect(service="payment", score=0.8)]
    found = build([made("S01", baseline=guess)], planned=1)
    assert found["baseline"]["total"]["top1"] == {"value": 0.0, "n": 1}
    assert found["baseline"]["per_scenario"]["S01"]["top3"] == {"value": 1.0, "n": 1}
    assert found["runs"][0]["baseline"] == ["checkout", "payment"]
    assert "Highest anomaly" in markdown(found)
