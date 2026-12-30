"""`make reconcile` without a cluster: what it says, and that a replay leaves nothing behind."""

from datetime import date
from typing import Any

import pytest

from lakehouse import reconcile
from lakehouse.trino import QueryFailed
from streaming.flink import submit

DAY = date(2026, 11, 2)
CART = ["cart", 2, 99, 100, 1.0, None, 0.5, 1, 1, 0, 1]
SINGLE = ["cart", "2026-11-02 06:06:00.000 UTC", 49, 50, 0, 0, None, 12.4, 1, "late", 1]


class Trino:
    """Answers questions with the given rows, one after the other."""

    def __init__(self, *answers: list[Any]) -> None:
        """Nothing was sent yet."""
        self.sent: list[str] = []
        self.answers = list(answers)

    def __call__(self, sql: str) -> list[list[Any]]:
        """One statement."""
        self.sent.append(sql)
        return self.answers.pop(0) if sql.startswith("SELECT") else []


def answers(requests: float, unexplained: int) -> list[list[Any]]:
    """What Trino says about a day with these differences in total."""
    total = ["**all**", 2, 99, 100, requests, None, 0.5, 1, 1, unexplained, 1]
    hours = [["2026-11-02 00:00:00.000 UTC", "2026-11-02 23:59:00.000 UTC"]]
    return [[total, CART], hours, [SINGLE]]


@pytest.mark.parametrize(
    ("requests", "unexplained", "good"), [(1.99, 0, True), (2.0, 0, False), (0.1, 1, False)]
)
def test_too_much_or_unexplained_is_not_good(requests: float, unexplained: int, good: bool) -> None:
    """One minute without a reason is enough, however small the total is."""
    assert reconcile.report(Trino(*answers(requests, unexplained)), DAY)[1] is good


def test_the_report_lists_services_and_single_minutes() -> None:
    """A service without errors has no share of them, and a missing minute shows as such."""
    text = "\n".join(reconcile.report(Trino(*answers(1.0, 0)), DAY)[0])
    assert "2026-11-02, from 00:00 to 23:59 UTC" in text
    assert "| cart | 2 | 99 | 100 | 1.00% | - | 0.50% | 1 | 1 | 0 |" in text
    assert "| cart | 06:06 | 49 / 50 | 0 / 0 | - / 12 | 1 | late |" in text


def test_a_day_that_nobody_has_is_an_error() -> None:
    """Not a comparison without differences."""
    with pytest.raises(QueryFailed, match="nothing to compare"):
        reconcile.report(Trino([["**all**", 0, *[None] * 9]]), DAY)


@pytest.mark.parametrize("fails", [False, True])
def test_a_replay_leaves_nothing_behind(fails: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    """Neither jobs, nor topics, nor the table, also if a job fails."""
    seen: list[str] = []

    def wait(name: str, state: str) -> None:
        """The first job ends or breaks."""
        if fails:
            raise submit.SubmitError(name)

    monkeypatch.setattr(reconcile, "kafka", lambda *args: seen.append(f"{args[1]} {args[-1]}"))
    monkeypatch.setattr(submit, "start", lambda name, *_: seen.append(f"start {name}"))
    monkeypatch.setattr(submit, "remove", lambda name: seen.append(f"remove {name}"))
    monkeypatch.setattr(submit, "wait", wait)
    monkeypatch.setattr(reconcile, "_until_read", lambda group: seen.append(f"read {group}"))
    trino = Trino()
    try:
        with reconcile.replayed(trino, DAY):
            assert not fails
    except submit.SubmitError:
        assert fails
    runs = [
        "start replay-log-templates",
        "read replay.log_templates",
        "remove replay-log-templates",
    ]
    assert ("\n".join(runs) in "\n".join(seen)) is not fails
    names = ["red-metrics", "log-templates", "change-cep"]
    gone = [*(f"remove replay-{name}" for name in names), "remove replay"]
    assert seen[-5:] == [*gone, "--delete replay[.].*"]
    assert trino.sent[-3:] == [
        f"DROP TABLE IF EXISTS lake.gold.replay_stream_{name}"
        for name in ("service_minute", "template_minute", "change")
    ]


def test_a_job_has_read_all_when_nothing_is_left(monkeypatch: pytest.MonkeyPatch) -> None:
    """Before its first checkpoint a job says nothing about where it is."""
    row = "replay.change_cep replay.{} 0 {} 9 {} - - -"
    answers = [
        "Consumer group 'replay.change_cep' has no active members.\n",
        row.format("otel.spans", "-", "-"),
        "\n".join([row.format("otel.spans", 9, 0), row.format("otel.metrics", 2, 7)]),
        "\n".join([row.format("otel.spans", 9, 0), row.format("otel.metrics", 9, 0)]),
    ]
    monkeypatch.setattr(reconcile, "kafka", lambda *_: answers.pop(0))
    monkeypatch.setattr("time.sleep", lambda _: None)
    reconcile._until_read("replay.change_cep")
    assert not answers


def test_one_feature_that_differs_is_named() -> None:
    """Features have to be equal, not only close."""
    counts = [["change", 3, 0, 1, 1], ["template", 900, 4, 0, 0]]
    odd = [["change", "cart", "2026-11-02 06:06:00 UTC", "", "no trouble", "trouble at 06:09"]]
    lines, good = reconcile.features(Trino(counts, odd), DAY)
    assert not good and "| template | 900 | 4 | 0 | 0 |" in lines
    assert lines[-1].endswith("Flink no trouble, Spark trouble at 06:09")
    assert reconcile.features(Trino(counts, []), DAY)[1]
    with pytest.raises(QueryFailed, match="no features"):
        reconcile.features(Trino([]), DAY)


def test_an_extra_job_differs_only_in_script_and_state() -> None:
    """It runs in the same way as those of the cluster, but never goes on from an old state."""
    found = submit.manifest("probe", "red_metrics/job.py", "probe.")
    job = found["spec"]["job"]
    assert found["metadata"] == {"name": "probe", "namespace": "lakehouse"}
    assert job["args"][-3:] == ["-py", "/app/streaming/flink/red_metrics/job.py", "probe."]
    assert job["upgradeMode"] == "stateless" and job["jarURI"].startswith("file://")
