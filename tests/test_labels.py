"""`make labels` without a cluster: where it writes, and what it says."""

from typing import Any

from lakehouse import labels


class Trino:
    """Keeps the statements and answers with the given rows, one after the other."""

    def __init__(self, *answers: list[Any]) -> None:
        """Nothing was sent yet."""
        self.sent: list[str] = []
        self.answers = list(answers)

    def __call__(self, sql: str) -> list[list[Any]]:
        """One statement; only those that ask or insert have an answer."""
        self.sent.append(sql)
        asks = sql.lstrip().startswith(("SELECT", "INSERT"))
        return [self.answers.pop(0)] if asks else []


def test_labels_are_written_next_to_the_truth() -> None:
    """Never into the lake, where the agents may read."""
    trino = Trino([1500])
    assert labels.write(trino) == 1500
    assert [text.split()[0] for text in trino.sent] == ["CREATE", "DELETE", "INSERT"]
    assert all(text.split("(")[0].rstrip().endswith(labels.TABLE) for text in trino.sent)
    assert labels.TABLE.startswith("truth.")


def test_the_report_says_what_a_change_gives_away() -> None:
    """For Phase 3: how many faults have one, and how often the others have one too."""
    trino = Trino([270, 151, 60], [250, 249], *([200, 249, 9, 900] for _ in range(3)))
    text = "\n".join(labels.report(trino))
    assert "270, caused by a change 151, without 119, of these with a decoy 60" in text
    assert "with an incident: 250, broken service among the suspects: 249" in text
    assert text.count("broken 200 of 249, others 9 of 900") == 3 and trino.answers == []
