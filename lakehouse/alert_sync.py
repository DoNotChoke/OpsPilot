"""`make alert-sync`: alerts of the shop from alert-bridge to the table lake.bronze.raw_alerts.

alert-bridge runs in profile agent and the lakehouse in profile data, and the machine is too small
for both. So alerts are kept in a file, and each run does what it can with what is there.
"""

import json
import subprocess
import sys
from collections.abc import Iterable, Sequence
from itertools import batched
from pathlib import Path
from typing import Any

import httpx2

from lakehouse.trino import NotDeployed, QueryFailed, Sql, connect
from target.injector import CONTEXT

FILE = Path(__file__).resolve().parents[1] / "data/alerts/alerts.jsonl"
TABLE = "lake.bronze.raw_alerts"
TEXTS = ("fingerprint", "name", "service", "severity", "summary", "incident_id")
TIMES = ("starts_at", "ends_at", "received_at")
COLUMNS = (*TEXTS, *TIMES)
BATCH = 500
FIELDS = ", ".join(
    f"'{c}', "
    + (f"to_char({c} AT TIME ZONE 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS.US\"Z\"')" if c in TIMES else c)
    for c in COLUMNS
)
READ = f"SELECT json_build_object({FIELDS}) FROM alerts"
Alert = dict[str, Any]


def of_bridge() -> list[Alert] | None:
    """All alerts that alert-bridge knows; None if its database does not run."""
    pod = ["kubectl", "--context", CONTEXT, "-n", "postgres", "exec", "postgres-0", "--"]
    command = [*pod, "psql", "-U", "postgres", "-d", "alert_bridge", "-At", "-c", READ]
    done = subprocess.run(command, capture_output=True, text=True, check=False)
    return [json.loads(line) for line in done.stdout.splitlines()] if done.returncode == 0 else None


def together(old: Iterable[Alert], new: Iterable[Alert]) -> list[Alert]:
    """Each alert once, in order of time. The newer version counts; it may have ended since."""
    found = {(a["fingerprint"], a["starts_at"]): a for a in (*old, *new)}
    return sorted(found.values(), key=lambda a: (a["starts_at"], a["fingerprint"]))


def merge(table: str, alerts: Sequence[Alert]) -> str:
    """One statement that adds new alerts and updates those that changed."""
    text = json.dumps([{c: a[c] for c in COLUMNS} for a in alerts]).replace("'", "''")
    types = ", ".join(f"{c} varchar" for c in COLUMNS)
    value = {c: f"from_iso8601_timestamp_nanos(s.{c})" if c in TIMES else f"s.{c}" for c in COLUMNS}
    changing = ("severity", "summary", "incident_id", "ends_at")
    return f"""MERGE INTO {table} t
USING UNNEST(CAST(json_parse('{text}') AS array(row({types})))) s ({", ".join(COLUMNS)})
ON t.fingerprint = s.fingerprint AND t.starts_at = {value["starts_at"]}
WHEN MATCHED AND ({" OR ".join(f"t.{c} IS DISTINCT FROM {value[c]}" for c in changing)})
THEN UPDATE SET {", ".join(f"{c} = {value[c]}" for c in changing)}
WHEN NOT MATCHED THEN INSERT ({", ".join(COLUMNS)}) VALUES ({", ".join(value.values())})"""


def sync(sql: Sql, alerts: Sequence[Alert], table: str = TABLE) -> int:
    """Create the table if needed and bring it up to date; returns how many rows changed."""
    sql(f"CREATE SCHEMA IF NOT EXISTS {table.rpartition('.')[0]}")
    columns = [f"{c} varchar" for c in TEXTS] + [f"{c} timestamp(6) with time zone" for c in TIMES]
    sql(f"CREATE TABLE IF NOT EXISTS {table} ({', '.join(columns)})")
    return sum(sql(merge(table, batch))[0][0] for batch in batched(alerts, BATCH))


def main() -> int:
    """First the file, then the table. Fails only if neither side is there."""
    old = [json.loads(line) for line in FILE.read_text().splitlines()] if FILE.exists() else []
    new = of_bridge()
    alerts = together(old, new or [])
    if new:
        FILE.parent.mkdir(parents=True, exist_ok=True)
        part = FILE.with_suffix(".part")
        part.write_text("".join(json.dumps(alert) + "\n" for alert in alerts))
        part.replace(FILE)
    print(f"{len(alerts)} alerts in {FILE.name}, {len(alerts) - len(old)} of them new")
    try:
        with connect() as sql:
            print(f"{sync(sql, alerts)} rows added or changed in {TABLE}")
    except NotDeployed:
        print("no lakehouse; run this again with profile data", file=sys.stderr)
        return 1 if new is None else 0
    except (QueryFailed, httpx2.HTTPError) as err:
        print(f"alert-sync: {err}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
