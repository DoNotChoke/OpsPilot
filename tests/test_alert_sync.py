"""Alerts of alert-bridge on their way to the lakehouse (P2-06)."""

import json
from pathlib import Path
from typing import Any

import pytest

from lakehouse import alert_sync
from lakehouse.trino import NotDeployed


def alert(minute: int, end: str | None = None, name: str = "Slow") -> dict[str, Any]:
    """An alert as the database returns it."""
    texts = dict.fromkeys(alert_sync.TEXTS, "x") | {"fingerprint": name, "name": name}
    at = f"2026-12-25T06:{minute:02}:00.000000Z"
    return {**texts, "starts_at": at, "ends_at": end, "received_at": at}


def test_the_newer_version_of_an_alert_counts() -> None:
    """It may have ended since; what the database forgot stays."""
    ended = alert(5, "2026-12-25T06:09:00.000000Z")
    found = alert_sync.together([alert(5), alert(1)], [ended, alert(9)])
    assert found == [alert(1), ended, alert(9)]


def test_a_quote_does_not_end_the_statement() -> None:
    """Summaries are free text."""
    text = alert_sync.merge("t", [{**alert(1), "summary": "can't"}])
    assert "can''t" in text and "WHEN NOT MATCHED" in text


@pytest.mark.parametrize(("bridge", "code"), [([alert(1)], 0), (None, 1)])
def test_without_a_lakehouse_the_file_is_kept(
    bridge: list[dict[str, Any]] | None,
    code: int,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The next run copies it. Only with neither side is there nothing to do."""

    def nothing() -> None:
        """No Trino."""
        raise NotDeployed("no")

    monkeypatch.setattr(alert_sync, "FILE", tmp_path / "alerts" / "alerts.jsonl")
    monkeypatch.setattr(alert_sync, "of_bridge", lambda: bridge)
    monkeypatch.setattr(alert_sync, "connect", nothing)
    assert alert_sync.main() == code
    lines = alert_sync.FILE.read_text().splitlines() if alert_sync.FILE.exists() else []
    assert [json.loads(line) for line in lines] == (bridge or [])
