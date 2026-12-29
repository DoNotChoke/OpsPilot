"""`make labels`: which suspect of an incident was really broken, in truth.shop.incident_labels.

Trino writes this as `admin`. Neither the Spark jobs nor the agents have a key for the truth, and
nothing in `lake.features` says which answer is right. `python -m lakehouse.labels` can run again
at any time; it replaces the whole table.
"""

import sys

import httpx2

from lakehouse.trino import NotDeployed, QueryFailed, Sql, connect

TABLE = "truth.shop.incident_labels"
CANDIDATES = "lake.features.feat_incident_candidate"
INCIDENTS = "lake.gold.fact_incident"
FAULTS = "truth.shop.fault_injections"
COLUMNS = {
    "incident_id": "varchar",
    "service": "varchar",
    "is_cause": "boolean",
    "injection_id": "varchar",
    "fault_type": "varchar",
    "changed": "boolean",  # a change of the shop caused the fault
    "decoy": "boolean",  # another service was changed shortly before
}
LATE = "INTERVAL '6' MINUTE"  # alerts look at five minutes, so they can come after the end


def labels(incidents: str = INCIDENTS, candidates: str = CANDIDATES, faults: str = FAULTS) -> str:
    """The query for all labels. An incident without a fault has none, so it is not learned from."""
    return f"""
        WITH matched AS (
            SELECT i.incident_id, max_by(f.injection_id, f.t_start) AS injection_id
            FROM {incidents} i JOIN {faults} f
                ON i.opened_at BETWEEN f.t_start AND f.t_end + {LATE}
                AND (i.source = 'generator') = (f.injection_id LIKE 'gen-%')
            GROUP BY i.incident_id
        )
        SELECT c.incident_id, c.service, c.service = f.target_service AS is_cause,
            f.injection_id, f.fault_type,
            json_extract_scalar(f.params, '$.change') IS NOT NULL AS changed,
            coalesce(json_extract_scalar(f.params, '$.decoy') = 'true', false) AS decoy
        FROM {candidates} c
        JOIN matched m ON m.incident_id = c.incident_id
        JOIN {faults} f ON f.injection_id = m.injection_id
    """


def write(sql: Sql) -> int:
    """Make the table again from the present suspects and faults; returns the number of rows."""
    kinds = ", ".join(f"{name} {kind}" for name, kind in COLUMNS.items())
    sql(f"CREATE TABLE IF NOT EXISTS {TABLE} ({kinds})")
    sql(f"DELETE FROM {TABLE}")
    return int(sql(f"INSERT INTO {TABLE} ({', '.join(COLUMNS)}) {labels()}")[0][0])


def report(sql: Sql) -> list[str]:
    """How well the generated faults are covered, and how much a change gives away."""
    [[faults, changed, decoys]] = sql(f"""
        SELECT count(*), count_if(json_extract_scalar(params, '$.change') IS NOT NULL),
            count_if(json_extract_scalar(params, '$.decoy') = 'true')
        FROM {FAULTS} WHERE injection_id LIKE 'gen-%'""")
    [[found, named]] = sql(f"""
        SELECT count(DISTINCT injection_id), count(DISTINCT if(is_cause, injection_id))
        FROM {TABLE} WHERE injection_id LIKE 'gen-%'""")
    lines = [
        f"generated faults: {faults}, caused by a change {changed}, without {faults - changed},"
        f" of these with a decoy {decoys}",
        f"with an incident: {found}, broken service among the suspects: {named}",
        "suspects of generated incidents whose features show",
    ]
    for text, condition in {
        "a change in the hour before": "minutes_since_change <= 60",
        "a change followed by trouble": "minutes_since_change <= 60 AND trouble_after_change",
        "a new log template (15 min)": "new_templates_15m > 0",
    }.items():
        [[cause, causes, other, others]] = sql(f"""
            SELECT count_if(is_cause AND {condition}), count_if(is_cause),
                count_if(NOT is_cause AND {condition}), count_if(NOT is_cause)
            FROM {CANDIDATES} JOIN {TABLE} USING (incident_id, service)
            WHERE injection_id LIKE 'gen-%'""")
        lines.append(f"  {text}: broken {cause} of {causes}, others {other} of {others}")
    return lines


def main() -> int:
    """Write the labels and say what Phase 3 has to know about them."""
    try:
        with connect() as sql:
            print(f"{write(sql)} labels in {TABLE}")
            print("\n".join(report(sql)))
    except NotDeployed as err:
        print(f"no lakehouse, run make up PROFILE=data first: {err}", file=sys.stderr)
        return 1
    except (QueryFailed, httpx2.HTTPError) as err:
        print(f"labels: {err}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
