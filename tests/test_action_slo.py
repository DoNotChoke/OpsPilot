"""When verify_slo calls a service recovered (ADR 0006)."""

import copy
from collections.abc import Sequence
from typing import Any

import pytest

from services.action_mcp.slo import queries, rollout_problems, verify
from services.common.http import BackendError
from tests.action_shop import APPS, FakeCluster, FakeMetrics, deployment, template


class Changing(FakeMetrics):
    """Metrics that move to the next state whenever verify_slo waits."""

    def __init__(self, *states: FakeMetrics | None) -> None:
        """The last state stays. None is a Prometheus that does not answer."""
        super().__init__()
        self.states, self.now = states, 0

    async def query(self, promql: str) -> list[Any]:
        """Answer from the current state."""
        state = self.states[min(self.now, len(self.states) - 1)]
        if state is None:
            raise BackendError("Prometheus did not answer: ConnectError")
        return await state.query(promql)

    async def sleep(self, _: float) -> None:
        """The next state."""
        self.now += 1


OK, BAD = FakeMetrics(), FakeMetrics(errors=1.0)


@pytest.mark.parametrize(
    ("states", "wait", "recovered", "waited"),
    [
        ([OK], 300, True, 60),  # never earlier: the first numbers are about the time before
        ([BAD], 60, False, 60),
        ([BAD] * 9 + [OK], 300, True, 90),
        ([OK, BAD, BAD, BAD, BAD, BAD, BAD, OK], 300, True, 70),
        ([OK] * 6 + [None, OK], 300, True, 70),  # one lost answer does not end it
    ],
)
async def test_the_requests_decide_after_a_minute(
    states: Sequence[FakeMetrics | None], wait: int, recovered: bool, waited: int
) -> None:
    """One look every ten seconds."""
    metrics = Changing(*states)
    seen = await verify(FakeCluster(), metrics, "currency", wait, metrics.sleep)
    assert (seen.recovered, seen.waited_s) == (recovered, waited)
    assert bool(seen.problems) is not recovered


@pytest.mark.parametrize(("wait", "recovered", "waited"), [(300, True, 80), (60, False, 60)])
async def test_new_pods_must_have_served_for_a_minute(
    wait: int, recovered: bool, waited: int
) -> None:
    """The rollout ends after 20 s; until then the old pods made the good numbers."""
    cluster, metrics = FakeCluster(), Changing(OK)
    status = cluster.objects[f"{APPS}/deployments/currency"]["status"]
    status["updatedReplicas"] = 0

    async def sleep(_: float) -> None:
        """Ten seconds pass."""
        metrics.now += 1
        if metrics.now == 2:
            status["updatedReplicas"] = 2

    seen = await verify(cluster, metrics, "currency", wait, sleep)
    assert (seen.recovered, seen.waited_s) == (recovered, waited)
    assert bool(seen.problems) is not recovered


async def test_no_answer_at_the_end_is_an_error() -> None:
    """Being blind is not the same as not recovered."""
    metrics = Changing(BAD, None)
    with pytest.raises(BackendError):
        await verify(FakeCluster(), metrics, "currency", 60, metrics.sleep)


@pytest.mark.parametrize(
    ("values", "problem"),
    [
        ({"errors": 0.2}, "error_ratio is 0.1, limit 0.05"),
        ({"p99_ms": 900.0}, "p99_ms is 900, limit 500"),
        ({"restarts": 1.0}, "restarts is 1, limit 0"),
        ({"unready_pods": 1.0}, "unready_pods is 1, limit 0"),
        ({"cpu_saturation": 1.0}, "cpu_saturation is 1, limit 0.9"),
        ({"memory_saturation": 0.99}, "memory_saturation is 0.99, limit 0.95"),
        ({"rate": 0.1}, "rate is 0.1 requests per second, usually 2"),
        ({"rate": None}, "rate is 0 requests per second, usually 2"),
    ],
)
async def test_each_signal_can_stop_the_recovery(
    values: dict[str, float | None], problem: str
) -> None:
    """The problem names the value and its limit."""
    metrics = Changing(FakeMetrics(**values))
    seen = await verify(FakeCluster(), metrics, "currency", 60, metrics.sleep)
    assert seen.problems == [problem]


async def test_a_service_that_never_has_requests_can_recover() -> None:
    """`image-provider` is only used by browsers."""
    metrics = Changing(FakeMetrics(rate=None, quantile_over_time=None))
    assert (await verify(FakeCluster(), metrics, "currency", 60, metrics.sleep)).recovered


def test_the_rollout_must_be_finished() -> None:
    """S05: the old pod serves all requests, while the new one cannot start."""
    good = deployment("currency", 5, template("demo:1"), replicas=1)
    assert rollout_problems(good) == []
    for change in (
        {"observedGeneration": 6},
        {"replicas": 2},  # the old pod is still there
        {"updatedReplicas": 0},
        {"availableReplicas": 0},
    ):
        bad = copy.deepcopy(good)
        bad["status"] |= change
        assert rollout_problems(bad), change
    assert rollout_problems(good | {"status": {}})


def test_requests_are_judged_over_two_minutes() -> None:
    """In one minute of light traffic, the first errors of a fault can get lost."""
    asked = queries("currency")
    assert all("currency" in promql for promql in asked.values())
    assert all("[2m]" in asked[name] for name in ("rate", "errors", "p99_ms"))
    assert "[3h:5m]" in asked["usual_rate"]
