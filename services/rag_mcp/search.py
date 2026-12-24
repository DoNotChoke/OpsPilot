"""Hybrid search: by words and by meaning, joined by rank, then ordered by a score."""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass

CANDIDATES = 20  # taken from each ranking
RERANKED = 10
RRF = 60  # the usual constant: a high rank in one list is not worth more than two good ones
MEANING = 0.7  # share of the score; the rest is for words


@dataclass(frozen=True)
class Match:
    """A piece of a document compared with a question."""

    document: str
    closeness: float  # cosine similarity of the vectors
    keywords: float  # Postgres' rank for the words; 0 without a common word
    share: float  # of the question's words that are in the piece

    @property
    def score(self) -> float:
        """0 to 1, comparable between questions."""
        return round(MEANING * max(self.closeness, 0) + (1 - MEANING) * self.share, 3)


def fuse(rankings: Iterable[Sequence[int]]) -> list[int]:
    """Reciprocal rank fusion: best first, by the sum of 1 / (60 + rank)."""
    points: dict[int, float] = {}
    for ranking in rankings:
        for rank, item in enumerate(ranking, start=1):
            points[item] = points.get(item, 0) + 1 / (RRF + rank)
    return sorted(points, key=lambda item: -points[item])


def best(matches: Sequence[Match], k: int) -> list[Match]:
    """The best piece of each of the k best documents."""
    everything = range(len(matches))
    by_meaning = sorted(everything, key=lambda i: -matches[i].closeness)[:CANDIDATES]
    with_words = [i for i in everything if matches[i].keywords > 0]
    by_words = sorted(with_words, key=lambda i: -matches[i].keywords)[:CANDIDATES]
    found: dict[str, Match] = {}
    chosen = [matches[i] for i in fuse([by_meaning, by_words])[:RERANKED]]
    for match in sorted(chosen, key=lambda match: -match.score):
        found.setdefault(match.document, match)
    return list(found.values())[:k]
