"""`make truth-sync`: copy finished truth records to the table truth.shop.fault_injections.

The file in data/truth/ stays the source, so evals need no lakehouse (docs/lakehouse.md).
"""

import json
import sys
from collections.abc import Sequence
from datetime import date
from itertools import batched
from pathlib import Path
from typing import Any

import httpx2

from evals.models import Truth
from lakehouse.trino import NotDeployed, QueryFailed, Sql, connect
from target.injector import TRUTH_DIR, TruthStore

SCHEMA = "truth.shop"
TABLE = "fault_injections"
TEXTS = ("injection_id", "scenario_id", "incident_hint", "target_service", "fault_type")
TIMES = ("t_start", "t_end")
COLUMNS = (*TEXTS, *TIMES, "expected_action_kinds", "params")
BATCH = 500  # Trino takes up to a million characters per statement


def finished(directory: Path = TRUTH_DIR) -> list[dict[str, Any]]:
    """All records of the local file; stops at a line that does not fit the contract."""
    path = TruthStore(directory).records
    if not path.exists():
        return []
    records = []
    for number, line in enumerate(path.read_text().splitlines(), 1):
        try:
            record: dict[str, Any] = json.loads(line)
            Truth.model_validate({name: record.get(name) for name in Truth.model_fields})
        except ValueError as err:
            raise ValueError(f"{path}, line {number}: {err}") from err
        records.append(record)
    return records


def create(schema: str) -> str:
    """The statement that makes the table, with one column per field of a record."""
    texts = ", ".join(f"{name} varchar" for name in TEXTS)
    times = ", ".join(f"{name} timestamp(6) with time zone" for name in TIMES)
    others = "expected_action_kinds array(varchar), params varchar"
    return f"CREATE TABLE IF NOT EXISTS {schema}.{TABLE} ({texts}, {times}, {others})"


def merge(schema: str, records: Sequence[dict[str, Any]]) -> str:
    """One statement that adds the records which the table does not have yet."""
    # each kind of fault has other parameters, so they stay JSON
    rows = [
        {**{c: r.get(c) for c in COLUMNS}, "params": json.dumps(r.get("params") or {})}
        for r in records
    ]
    text = json.dumps(rows).replace("'", "''")
    kinds = ", ".join(f"{c} {'array(varchar)' if c == COLUMNS[-2] else 'varchar'}" for c in COLUMNS)
    values = [f"from_iso8601_timestamp(s.{c})" if c in TIMES else f"s.{c}" for c in COLUMNS]
    return f"""MERGE INTO {schema}.{TABLE} t
USING UNNEST(CAST(json_parse('{text}') AS array(row({kinds})))) s ({", ".join(COLUMNS)})
ON t.injection_id = s.injection_id AND t.t_start = from_iso8601_timestamp(s.t_start)
WHEN NOT MATCHED THEN INSERT ({", ".join(COLUMNS)}) VALUES ({", ".join(values)})"""


def sync(sql: Sql, records: Sequence[dict[str, Any]], schema: str = SCHEMA) -> int:
    """Create the table if needed and add what is missing; returns how many rows are new."""
    sql(f"CREATE SCHEMA IF NOT EXISTS {schema}")
    sql(create(schema))
    return sum(sql(merge(schema, batch))[0][0] for batch in batched(records, BATCH))


def replace(
    sql: Sql,
    records: Sequence[dict[str, Any]],
    prefix: str,
    first: date,
    end: date,
    schema: str = SCHEMA,
) -> None:
    """Put these records in the place of those with the same prefix that began in this time."""
    sync(sql, [], schema)
    sql(
        f"DELETE FROM {schema}.{TABLE} WHERE injection_id LIKE '{prefix}%'"
        f" AND t_start >= TIMESTAMP '{first} 00:00:00 UTC'"
        f" AND t_start < TIMESTAMP '{end} 00:00:00 UTC'"
    )
    sync(sql, records, schema)


def main() -> int:
    """Copy and say what happened; exit 1 when the lakehouse cannot be reached."""
    try:
        records = finished()
        with connect() as sql:
            added = sync(sql, records)
    except NotDeployed as err:
        print(f"no lakehouse, run make up PROFILE=data first: {err}", file=sys.stderr)
        return 1
    except (ValueError, QueryFailed, httpx2.HTTPError) as err:
        print(f"truth-sync: {err}", file=sys.stderr)
        return 1
    print(f"{len(records)} finished records, {added} of them new in {SCHEMA}.{TABLE}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
