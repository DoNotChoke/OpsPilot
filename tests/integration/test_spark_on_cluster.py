"""Generated files and the real shop through the Spark jobs on the cluster (P2-05, P2-06)."""

import json
import re
import time
import uuid
from collections import Counter
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any

import pytest

from generator.days import file_name
from generator.storage import Bucket, landing, unpack
from lakehouse import labels
from lakehouse.spark.main import FEATURES, GOLD
from lakehouse.spark.silver import SMOKE, STAGES
from lakehouse.submit import pod, run
from lakehouse.trino import QueryFailed, Sql, connect
from scripts.kafka_smoke import kafka
from services.opsdata_mcp.backends.loki import LokiLogs
from tests.integration.support import kubectl_json, port_forward

pytestmark = pytest.mark.integration
DAY = date(2026, 11, 5)  # the first day with logs in JSON
AROUND = ["--day", str(DAY - timedelta(days=1)), "--days", "3"]  # clocks differ, spans come late
TABLES = {
    "silver.stg_spans": "trace_id, span_id, duration_ms, copies, origin",
    "silver.stg_logs": "service, time, level, message, template_id, copies, origin",
    "silver.stg_metrics": "service, pod, name, time, value, unit",
    "silver.stg_k8s_events": "object, reason, time",
    "silver.stg_changes": "target, time, detail",
    "silver.stg_calls": "trace_id, span_id, caller, service, duration_ms, failed, arrived",
    "gold.fact_deployment": "service, time, kind, detail",
    "gold.service_dependency_edge": "caller, service, minute, requests, errors, p99_ms",
    "gold.fact_alert": "name, service, starts_at, ends_at, summary",
    "features.feat_service_window": "service, moment, p95_change_60m, trouble_after_change",
    "features.feat_incident_candidate": "incident_id, service, alert_rank, error_ratio_5m",
    "gold.fact_service_minute": "service, minute, requests, errors, p50_ms, p95_ms, p99_ms",
}
QUERIES = Path(__file__).resolve().parents[2] / "lakehouse/queries"
BROKER = "events-kafka-bootstrap.kafka:9092"
COMPARE = """
from pyspark.sql import functions as F
from lakehouse.spark.bronze import files, records
from lakehouse.spark.session import start
from lakehouse.spark.silver import CAME, STAGES
spark = start()
for step in STAGES.values():
    name = f"{hour}".replace("TOPIC", step.topic)
    file = files(spark, step.topic, "{day}").where(F.col("origin") == name)
    kafka = spark.read.format("kafka").option("kafka.bootstrap.servers", "{broker}")
    kafka = records(kafka.option("subscribe", f"{prefix}{{step.topic}}").load(), "probe")
    one, other = (
        step.rows(rows).drop(*CAME).select(F.to_json(F.struct("*")).alias("row"))
        for rows in (file, kafka)
    )
    lost, extra = one.exceptAll(other).count(), other.exceptAll(one).count()
    print("same", step.topic, one.count(), lost, extra)
"""


@pytest.fixture(scope="module")
def sql() -> Iterator[Sql]:
    """Trino as admin."""
    if not kubectl_json("lakehouse", "get", "pods", "-l", "app.kubernetes.io/name=trino")["items"]:
        pytest.skip("the lakehouse is not deployed; run make up PROFILE=data")
    with connect() as found:
        yield found


@pytest.fixture(scope="module")
def injected() -> Counter[str]:
    """What the generator says it did to the spans of the day."""
    total = Counter[str]()
    with landing() as place:
        bucket = Bucket(*place)
        with ThreadPoolExecutor(8) as pool:
            names = map(partial(file_name, "defects", DAY), range(24))
            for content in pool.map(bucket.read, names):
                [counts] = unpack(content)
                total.update(json.loads(counts))
    return total


def submit(*argv: str) -> list[dict[str, Any]]:
    """Run jobs in a pod and return what each reports."""
    log: list[str] = []
    assert run(pod(argv), log.append) == 0, log[-30:]
    return [json.loads(line) for line in log if line.startswith('{"job"')]


def fingerprint(sql: Sql) -> dict[str, Any]:
    """Number of rows and a checksum of their content, for the three days."""
    days = f"day BETWEEN DATE '{DAY}' - INTERVAL '1' DAY AND DATE '{DAY}' + INTERVAL '1' DAY"
    return {
        table: sql(f"SELECT count(*), checksum(ROW({columns})) FROM lake.{table} WHERE {days}")
        for table, columns in TABLES.items()
    }


def test_a_day_reaches_gold_and_a_second_run_changes_nothing(
    sql: Sql, injected: Counter[str]
) -> None:
    """Every copy that the generator made is removed, and nothing else; no log is lost."""
    reports = submit("bronze", "silver", "gold", "features", *AROUND)
    assert len(reports) == 54 and not any(report.get("dead_letters") for report in reports)
    own = f"origin LIKE 'otel.spans/day={DAY}/%' AND origin NOT LIKE '%.from-%'"
    late = " OR ".join(
        f"origin = 'otel.spans/day={DAY + timedelta(days=(h + 1) // 24)}"
        f"/hour={(h + 1) % 24:02}.from-{h:02}.jsonl.gz'"
        for h in range(24)
    )
    [[rows, spans, removed, in_late]] = sql(f"""
        SELECT count(*), count(DISTINCT (trace_id, span_id)), sum(copies - 1), count_if({late})
        FROM lake.silver.stg_spans WHERE {own} OR {late}
    """)
    assert rows == spans == injected["spans"]
    assert removed == injected["duplicate_spans"] > 1000
    # the others were late too, but came within their hour
    assert 1000 < in_late < injected["late_spans"]
    [[logs, still_json]] = sql(f"""
        SELECT count(*), count_if(message LIKE '{{%') FROM lake.silver.stg_logs
        WHERE origin LIKE 'otel.logs/day={DAY}/%' AND service <> 'frontend-proxy'
    """)
    assert logs == injected["logs"] and injected["json_logs"] > 0 and still_json == 0
    before = fingerprint(sql)
    submit("bronze", "silver", "gold", "features", "--day", str(DAY))
    assert fingerprint(sql) == before


def test_every_minute_finds_one_owner(sql: Sql) -> None:
    """Also around the change of 4 November, and the job runs once for several days."""
    [report] = submit("dim_service", *AROUND)
    assert report["versions"] > report["services"]
    found = sql("""
        SELECT f.service, f.minute, count(d.owner) FROM lake.gold.fact_service_minute f
        LEFT JOIN lake.silver.dim_service d ON d.service = f.service AND f.minute >= d.valid_from
            AND (d.valid_to IS NULL OR f.minute < d.valid_to)
        GROUP BY f.service, f.minute, f.source HAVING count(d.owner) <> 1
    """)
    assert found == []
    owners = sql("""
        SELECT d.owner, bool_and(f.minute < TIMESTAMP '2026-11-04 10:00:00 UTC'),
            bool_or(f.minute < TIMESTAMP '2026-11-04 10:00:00 UTC')
        FROM lake.gold.fact_service_minute f JOIN lake.silver.dim_service d
        ON d.service = f.service AND f.minute >= d.valid_from
            AND (d.valid_to IS NULL OR f.minute < d.valid_to)
        WHERE f.service = 'currency' AND f.day = DATE '2026-11-04' GROUP BY d.owner ORDER BY 1
    """)
    assert owners == [["team-checkout", False, False], ["team-payments", True, True]]


def test_the_alerts_of_generated_days_find_most_faults(sql: Sql) -> None:
    """The truth is only used here, to count. Every incident belongs to a fault."""
    faults = """SELECT injection_id, target_service AS service, t_start, t_end
        FROM truth.shop.fault_injections WHERE injection_id LIKE 'gen-%'
        AND t_start >= TIMESTAMP '2026-11-02 00:00:00 UTC'
        AND t_start < TIMESTAMP '2026-11-09 00:00:00 UTC'"""
    late = "INTERVAL '6' MINUTE"  # the last five minutes count together
    both = f"""FROM (SELECT * FROM lake.gold.fact_incident WHERE source = 'generator'
            AND day BETWEEN DATE '2026-11-02' AND DATE '2026-11-08') i
        FULL JOIN ({faults}) f ON i.opened_at BETWEEN f.t_start AND f.t_end + {late}"""
    [[found, wrong, named, wanted]] = sql(f"""
        SELECT count(DISTINCT if(i.incident_id IS NOT NULL, f.injection_id)),
            count_if(f.injection_id IS NULL),
            count(DISTINCT if(contains(i.services, f.service), f.injection_id)),
            count(DISTINCT f.injection_id) {both}
    """)
    assert wanted == 21 and found >= 17 and wrong <= 2
    assert named == found  # the broken service is always among those with an alert


def test_the_incidents_of_the_shop_are_those_of_alert_bridge(sql: Sql) -> None:
    """Of the evals in December: the same alerts together, and the same ones apart."""
    pairs = sql("""
        SELECT DISTINCT i.incident_id, a.bridge_incident FROM lake.gold.fact_incident i
        CROSS JOIN UNNEST(i.alerts) AS u (name, service, starts_at)
        JOIN lake.gold.fact_alert a ON a.name = u.name AND a.service = u.service
            AND a.starts_at = u.starts_at AND a.source = i.source
        WHERE i.source = 'shop'
    """)
    if not pairs:
        pytest.skip("no alerts of the shop in the lakehouse; run make alert-sync")
    assert len(pairs) == len({mine for mine, _ in pairs}) == len({theirs for _, theirs in pairs})


@pytest.mark.parametrize("path", sorted(QUERIES.glob("*.sql")), ids=lambda path: path.stem)
def test_a_sample_query_answers_an_agent_quickly(path: Path) -> None:
    """As the user that agents will have."""
    with connect("agents") as ask:
        ask("SELECT 1")  # opens the connection
        begin = time.monotonic()
        assert ask(path.read_text())
        assert time.monotonic() - begin < 5


def test_every_table_for_agents_has_a_sample_query() -> None:
    """One file per table, with its name."""
    assert {path.stem for path in QUERIES.glob("*.sql")} == {*GOLD, *FEATURES}


def test_a_label_finds_its_suspect_but_no_agent_finds_the_label(sql: Sql) -> None:
    """One label per suspect of an incident with a fault, and at most one of them is the cause."""
    assert labels.write(sql) > 0
    both = f"{labels.TABLE} JOIN {labels.CANDIDATES} USING (incident_id, service)"
    [[joined]] = sql(f"SELECT count(*) FROM {both}")
    [[rows, most]] = sql(f"""
        SELECT sum(suspects), max(causes) FROM (SELECT count(*) AS suspects,
            count_if(is_cause) AS causes FROM {labels.TABLE} GROUP BY incident_id)""")
    assert joined == rows and most == 1
    with connect("agents") as ask:
        assert ask(f"SELECT count(*) FROM {labels.CANDIDATES}")[0][0] > 0
        for statement in (f"SELECT * FROM {labels.TABLE}", "SHOW TABLES FROM truth.shop"):
            with pytest.raises(QueryFailed, match="Access Denied"):
                ask(statement)


def probe(script: str) -> list[str]:
    """Run a script with the image and settings of the jobs, and return its lines."""
    manifest = pod(["bronze", "--day", str(DAY)])
    manifest["metadata"]["name"] = "spark-probe"
    [container] = manifest["spec"]["containers"]
    container["command"] = [
        "sh",
        "-c",
        'printf %s "$PROBE" > /tmp/probe.py && exec spark-submit "--master=local[4]" /tmp/probe.py',
    ]
    container["args"] = []
    container["env"].append({"name": "PROBE", "value": script})
    log: list[str] = []
    assert run(manifest, log.append) == 0, log[-30:]
    return log


def test_kafka_and_a_file_give_the_same_rows(sql: Sql) -> None:
    """An hour of the generator, once as files and once through topics made for this test."""
    prefix, topics = f"probe-{uuid.uuid4().hex[:6]}.", [step.topic for step in STAGES.values()]
    hour = 14
    try:
        with landing() as place:
            for topic in topics:  # one after the other: the tools share the memory of the broker
                lines = unpack(Bucket(*place).read(file_name(topic, DAY, hour)))
                kafka("kafka-topics", "--create", "--topic", prefix + topic, "--partitions", "3")
                text = "".join(f"{line}\n" for line in lines)
                kafka("kafka-console-producer", "--topic", prefix + topic, stdin=text)
        name = file_name("TOPIC", DAY, hour)
        script = COMPARE.format(hour=name, day=DAY, broker=BROKER, prefix=prefix)
        found = [line.split()[1:] for line in probe(script) if line.startswith("same ")]
    finally:
        kafka("kafka-topics", "--delete", "--topic", f"{re.escape(prefix)}.*")
    assert [topic for topic, *_ in found] == topics
    assert all(int(rows) > 0 for _, rows, *_ in found[:3])  # events and changes can be rare
    assert all(differences == ["0", "0"] for *_, differences in ((t, n, d) for t, n, *d in found))


async def test_the_shop_reaches_silver_with_the_templates_of_opsdata(sql: Sql) -> None:
    """Up to now, nothing missing, and a message that breaks its contract is kept."""
    mark, today = uuid.uuid4().hex, f"{datetime.now(UTC):%Y-%m-%d}"
    broken = {"ts": f"{today}T00:00:00Z", "kind": "deploy", "target": SMOKE, "detail": "x"}
    kafka(
        "kafka-console-producer",
        "--topic",
        "change.events",
        stdin=json.dumps({**broken, "by": mark}),
    )
    with port_forward("observability", {"loki": 3100}) as urls:
        backend = LokiLogs(urls["loki"])
        seen = [await backend.search_logs(name, None, "30m", 50) for name in ("payment", "cart")]
    raw, _, changes = submit("raw_shop", "stg_logs", "stg_changes", "--day", today)
    assert raw["missing"] == 0 and raw["change.events"] >= 1 and changes["dead_letters"] >= 1
    [[reason]] = sql(f"SELECT reason FROM lake.bronze.dead_letters WHERE payload LIKE '%{mark}%'")
    assert "must not contain" in reason
    for found in seen:
        rows = sql(f"""
            SELECT DISTINCT template_id, level FROM lake.silver.stg_logs
            WHERE service = '{found.service}' AND day = DATE '{today}' AND source = 'shop'
        """)
        assert found.logs and {(g.template_id, g.level) for g in found.logs} <= set(
            map(tuple, rows)
        )
