"""`make truth-sync` without a cluster: which statements it sends, and what no agent may have."""

import json
import re
from pathlib import Path
from typing import Any

import pytest

from target import truth_sync

ROOT = Path(__file__).resolve().parents[1]
RECORD = {
    "injection_id": "inj-0007",
    "scenario_id": "S01",
    "incident_hint": None,
    "target_service": "payment",
    "fault_type": "latency",
    "t_start": "2026-12-21T08:10:00Z",
    "t_end": "2026-12-21T08:25:00Z",
    "expected_action_kinds": ["none"],
    "params": {"note": "it's slow"},
}


class Trino:
    """Keeps the statements and says that each changed one row."""

    def __init__(self) -> None:
        """Nothing was sent yet."""
        self.sent: list[str] = []

    def __call__(self, sql: str) -> list[list[Any]]:
        """One statement; a MERGE answers with the number of new rows."""
        self.sent.append(sql)
        return [[1]] if sql.startswith("MERGE") else []


def test_the_table_is_made_before_the_first_row() -> None:
    """In the catalog of the truth, never in the lake."""
    trino = Trino()
    assert truth_sync.sync(trino, [RECORD]) == 1
    schema, table, merge = trino.sent
    assert schema == "CREATE SCHEMA IF NOT EXISTS truth.shop"
    assert table.startswith("CREATE TABLE IF NOT EXISTS truth.shop.fault_injections")
    assert merge.startswith("MERGE INTO truth.shop.fault_injections")


def test_a_quote_in_a_record_does_not_end_the_text() -> None:
    """The records go as one JSON text; `params` stays JSON, since each fault has other ones."""
    [literal] = re.findall(
        r"json_parse\('((?:[^']|'')*)'\)", truth_sync.merge("truth.shop", [RECORD])
    )
    [sent] = json.loads(literal.replace("''", "'"))
    assert json.loads(sent.pop("params")) == {"note": "it's slow"}
    assert sent == {k: v for k, v in RECORD.items() if k != "params"}


def test_many_records_go_in_several_statements() -> None:
    """Trino refuses a statement of more than a million characters."""
    trino = Trino()
    records = [{**RECORD, "injection_id": f"inj-{n:04d}"} for n in range(1001)]
    assert truth_sync.sync(trino, records) == 3  # one per statement, as this Trino says
    assert max(map(len, trino.sent)) < 1_000_000


def test_only_finished_records_are_read(tmp_path: Path) -> None:
    """active.json is the fault that still runs."""
    assert truth_sync.finished(tmp_path) == []
    (tmp_path / "active.json").write_text(json.dumps({"record": RECORD}))
    assert truth_sync.finished(tmp_path) == []
    (tmp_path / "fault_injections.jsonl").write_text(json.dumps(RECORD) + "\n")
    assert truth_sync.finished(tmp_path) == [RECORD]


def test_a_broken_line_stops_the_sync(tmp_path: Path) -> None:
    """With the number of the line, so that somebody can look at it."""
    lines = [json.dumps(RECORD), json.dumps({**RECORD, "t_end": "2026-12-20T00:00:00Z"})]
    (tmp_path / "fault_injections.jsonl").write_text("\n".join(lines))
    with pytest.raises(ValueError, match="line 2"):
        truth_sync.finished(tmp_path)


def test_no_agent_or_service_refers_to_a_key_of_the_lakehouse() -> None:
    """Nor to a file on disk: with one of these somebody could read the truth (CLAUDE.md 6)."""
    folders = ["agents", "gateway", "services", "infra/values", "infra/k8s", "infra/argocd"]
    files = [f for d in folders for f in (ROOT / d).rglob("*") if f.suffix in {".yaml", ".tpl"}]
    files = [f for f in files if "node_modules" not in f.parts and ".venv" not in f.parts]
    secret = re.compile(r"s3-(identities|lakekeeper|trino|spark|generator)|trino-users|data/truth")
    found = {f.relative_to(ROOT).as_posix() for f in files if secret.search(f.read_text())}
    assert found == {
        "infra/k8s/lakehouse/setup.yaml",
        "infra/values/seaweedfs.yaml",
        "infra/values/trino.yaml",
    }
