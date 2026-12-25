"""Baseline (a) of PROJECT §8.2: blame the service with the highest anomaly score. No model."""

from collections.abc import Iterable, Sequence

from evals.models import Attempt, Frozen, Stat, Suspect


class Ranking(Frozen):
    """How often the target was the first suspect, or among the first three."""

    top1: Stat
    top3: Stat


def highest_anomaly(suspects: Iterable[Suspect]) -> list[str]:
    """Unusual services, the most unusual first; equal scores go by name."""
    unusual = [suspect for suspect in suspects if suspect.score > 0]
    return [s.service for s in sorted(unusual, key=lambda s: (-s.score, s.service))]


def judge(attempts: Sequence[Attempt]) -> Ranking:
    """The baseline on the same runs as the agents. No data is a wrong answer."""

    def share(depth: int) -> Stat:
        """Share of the runs with the target among the first `depth` suspects."""
        hits = [
            a.run.truth.target_service in highest_anomaly(a.baseline)[:depth]
            for a in attempts
            if a.run is not None
        ]
        return Stat(value=sum(hits) / len(hits) if hits else None, n=len(hits))

    return Ranking(top1=share(1), top3=share(3))
