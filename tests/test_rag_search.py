"""Rank fusion and the final order."""

from hypothesis import given
from hypothesis import strategies as st

from services.rag_mcp.search import Match, best, fuse

RANKING = st.lists(st.integers(0, 20), unique=True)
MATCH = st.builds(
    Match,
    document=st.sampled_from("abcdef"),
    closeness=st.floats(-1, 1),
    keywords=st.floats(0, 5),
    share=st.floats(0, 1),
)


def test_good_places_in_both_rankings_beat_one_first_place() -> None:
    """The reason to join two rankings."""
    assert fuse([[1, 2, 3], [4, 2, 5]])[0] == 2


@given(RANKING, RANKING)
def test_fusion_keeps_everything_once(first: list[int], second: list[int]) -> None:
    """Nothing gets lost or doubled, and a ranking alone keeps its order."""
    fused = fuse([first, second])
    assert sorted(fused) == sorted({*first, *second})
    assert fuse([first]) == fuse([first, first]) == first


def test_the_words_of_the_question_decide_between_equal_meanings() -> None:
    """The simple rerank."""
    matches = [Match("a", 0.6, 0.1, 0.2), Match("b", 0.6, 0.1, 0.9)]
    assert [match.document for match in best(matches, 2)] == ["b", "a"]


def test_nearly_equal_scores_are_not_a_tie() -> None:
    """Rounding is for the answer, not for the order."""
    matches = [Match("a", 0.6, 0.5, 0.5), Match("b", 0.5999, 0.1, 0.5005)]
    assert [match.document for match in best(matches, 2)] == ["b", "a"]


def test_a_document_without_a_common_word_is_still_found() -> None:
    """By its meaning."""
    assert [match.document for match in best([Match("a", 0.7, 0, 0)], 3)] == ["a"]


@given(st.lists(MATCH, max_size=40), st.integers(1, 5))
def test_documents_come_once_and_best_first(matches: list[Match], k: int) -> None:
    """For any input; an answer is empty only without documents."""
    found = best(matches, k)
    names = [match.document for match in found]
    assert len(names) == len(set(names)) <= k
    assert bool(found) == bool(matches)
    scores = [match.score for match in found]
    assert scores == sorted(scores, reverse=True)
    assert all(0 <= score <= 1 for score in scores)
