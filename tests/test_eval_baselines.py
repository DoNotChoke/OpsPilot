"""Tests for the baseline without a model."""

from datetime import UTC, datetime, timedelta

from hypothesis import given
from hypothesis import strategies as st

from evals.baselines import highest_anomaly, judge
from evals.models import Attempt, Run, Suspect, Truth

START = datetime(2026, 12, 25, 8, 0, tzinfo=UTC)


def made(suspects: list[Suspect], scored: bool = True) -> Attempt:
    """An attempt with a fault in payment."""
    truth = Truth(
        injection_id="inj-0001",
        scenario_id="S01",
        target_service="payment",
        fault_type="latency",
        t_start=START,
        t_end=START + timedelta(minutes=5),
        expected_action_kinds=["none"],
    )
    return Attempt(
        scenario_id="S01",
        number=1,
        started=START,
        ended=START,
        run=Run(truth=truth) if scored else None,
        error=None if scored else "broken",
        baseline=suspects,
    )


def suspects(**scores: float) -> list[Suspect]:
    """Services with their scores."""
    return [Suspect(service=name, score=score) for name, score in scores.items()]


def test_the_highest_score_is_the_first_suspect() -> None:
    """In any order of the input."""
    found = highest_anomaly(suspects(cart=0.1, payment=0.7, checkout=0.9))
    assert found == ["checkout", "payment", "cart"]


def test_a_normal_service_is_no_suspect() -> None:
    """Otherwise the alphabet would fill the top 3."""
    assert highest_anomaly(suspects(ad=0, payment=0.2)) == ["payment"]


def test_top_1_and_top_3_are_judged_like_the_agents() -> None:
    """Runs without data are wrong, runs that were not scored do not count."""
    runs = [
        made(suspects(payment=0.9, checkout=0.5)),
        made(suspects(a=0.9, b=0.8, payment=0.7)),
        made(suspects(a=0.9, b=0.8, c=0.7, payment=0.6)),
        made([]),
        made(suspects(payment=1), scored=False),
    ]
    found = judge(runs)
    assert (found.top1.value, found.top1.n) == (0.25, 4)
    assert (found.top3.value, found.top3.n) == (0.5, 4)


@given(st.lists(st.tuples(st.sampled_from("abcde"), st.floats(0, 1)), unique_by=lambda x: x[0]))
def test_the_order_never_depends_on_the_input(pairs: list[tuple[str, float]]) -> None:
    """Equal scores must not be decided by chance."""
    found = [Suspect(service=name, score=score) for name, score in pairs]
    assert highest_anomaly(found) == highest_anomaly(found[::-1])
