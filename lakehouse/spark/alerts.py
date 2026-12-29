"""Alerts, and the incidents that they belong to.

Alerts of the shop come from Prometheus by way of alert-bridge (`make alert-sync`). Generated days
never went through Prometheus, so their alerts are found here, with the thresholds of
observability/rules/shop.yaml. Neither knows what was really broken.
"""

import dataclasses
from collections.abc import Iterable, Set
from datetime import UTC, date, datetime, timedelta
from typing import NamedTuple

from pyspark.sql import Column, DataFrame, Row, SparkSession, Window
from pyspark.sql import functions as F

from lakehouse.spark.bronze import GENERATOR, SHOP
from lakehouse.spark.calls import SERVICE_DEPENDENCY_EDGE, STG_CALLS, as_known
from lakehouse.spark.session import ensure, replace
from lakehouse.spark.silver import STG_METRICS
from services.alert_bridge.grouping import Alert, Call, file_alerts

RAW_ALERTS = "lake.bronze.raw_alerts"  # filled by lakehouse/alert_sync.py
FACT_ALERT = "lake.gold.fact_alert"
FACT_INCIDENT = "lake.gold.fact_incident"
ALERTS = """
    name string, service string, severity string, summary string,
    starts_at timestamp, ends_at timestamp COMMENT 'NULL: nobody saw it end',
    known_at timestamp COMMENT 'When alert-bridge got it; for generator the same as starts_at',
    fingerprint string COMMENT 'Same for the same name and service',
    bridge_incident string COMMENT 'Incident of alert-bridge; NULL for generator',
    source string COMMENT 'generator: found by a job; shop: from Prometheus', day date
"""
INCIDENTS = """
    incident_id string, opened_at timestamp COMMENT 'Start of its first alert',
    ended_at timestamp COMMENT 'End of its last alert; NULL: nobody saw one of them end',
    severity string COMMENT 'The worst of its alerts',
    first_service string COMMENT 'Had the first alert. That is not always the cause',
    services array<string>,
    alerts array<struct<name: string, service: string, starts_at: timestamp>>,
    source string COMMENT 'generator or shop', day date COMMENT 'Day of opened_at'
"""
BEFORE = timedelta(hours=2)  # the usual values need the hour before
AFTER = timedelta(hours=3)  # to see the end of an alert that starts before midnight
NEAR = timedelta(minutes=2)  # between alerts of one incident, as in alert-bridge
OPEN_FOR = timedelta(minutes=30)  # so long an incident takes new alerts; also from there
MINUTES = 5  # looked at together. Prometheus takes 2, but here are ten times fewer requests
USUAL = (-64, -5)  # minutes to compare with
FEW = 2  # so many calls must be bad; a single one is no incident
ENOUGH = 30  # traces in five minutes, below which chance alone looks like missing ones
CPU_LIMITS = {"ad": 1.0, "recommendation": 1.0}  # the other services have none
GAUGES = {
    "container.cpu.usage": "cpu",
    "container.memory.working_set": "memory",
    "k8s.container.memory_limit": "memory_limit",
    "k8s.container.ready": "waiting",  # turned round below: 1 if a pod is not ready
    "k8s.container.restarts": "restarts",
    "k8s.deployment.available": "available",
    "k8s.deployment.desired": "desired",
}


class Rule(NamedTuple):
    """An alert rule in SQL, for one service and minute."""

    severity: str
    holds: bool  # has to be true for a minute before it counts
    condition: str
    value: str
    text: str


RULES = {
    "ShopRequestErrors": Rule(
        *("critical", True, f"failed >= {FEW} AND try_divide(failed, calls) > 0.05"),
        *("100 * try_divide(failed, calls)", "%.0f%% of the requests fail"),
    ),
    "ShopRequestsSlow": Rule(
        *("warning", True, "wait > 200 AND NOT coalesce(wait <= 3 * usual_wait, false)"),
        *("wait", "callers wait %.0f ms (p99)"),
    ),
    "ShopRequestsMissing": Rule(
        "critical",
        True,
        # calls of one trace come together, so their number jumps more than that of the traces
        f"usual_traces >= {ENOUGH} AND try_divide(traces, usual_traces) < 0.4 AND all_calls > 0",
        *("100 * try_divide(traces, usual_traces)", "%.0f%% of the usual requests arrive"),
    ),
    "ShopPodsUnavailable": Rule(
        # also a new version that cannot start while the old one still serves
        *("critical", True, "greatest(desired - available, waiting) > 0"),
        *("greatest(desired - available, waiting)", "%.0f pods are not available"),
    ),
    "ShopContainerRestarted": Rule(
        *("warning", False, "restarted > 0", "restarted", "%.0f restarts in 3 minutes"),
    ),
    "ShopCpuSaturated": Rule(
        *("warning", True, "cpu / cpu_limit > 0.8"),
        *("100 * cpu / cpu_limit", "uses %.0f%% of its CPU limit"),
    ),
    "ShopMemorySaturated": Rule(
        "warning",
        True,
        "used > 0.95 OR (used > 0.7 AND used > 1.5 * usual_used)",
        *("100 * used", "uses %.0f%% of its memory limit"),
    ),
}


def gauges(metrics: DataFrame, *keys: str | Column) -> DataFrame:
    """The numbers of Kubernetes side by side, for each service and minute."""
    return (
        metrics.where(F.col("name").isin(*GAUGES) & F.col("service").isNotNull())
        .withColumn("value", F.expr("if(name = 'k8s.container.ready', 1 - value, value)"))
        .groupBy(*keys)
        .pivot("name", list(GAUGES))
        .agg(F.max("value"))
        .withColumnsRenamed(GAUGES)
    )


def signals(calls: DataFrame, metrics: DataFrame, begin: datetime, end: datetime) -> DataFrame:
    """What the rules look at, for every service and minute; each value covers the time up to it."""
    spark, minute = calls.sparkSession, F.date_trunc("minute", "time").alias("minute")
    seen = (
        calls.where("service <> 'flagd'")  # long streams, always slow
        .groupBy("service", minute)
        .agg(
            F.count("*").alias("n"),
            F.count_distinct("trace_id").alias("users"),
            F.count_if("failed").alias("bad"),
            F.collect_list("duration_ms").alias("waits"),
        )
    )
    resources = gauges(metrics, "service", minute)
    times = F.sequence(F.lit(begin), F.lit(end - timedelta(minutes=1)), F.expr("INTERVAL 1 MINUTE"))
    services = seen.select("service").union(resources.select("service")).distinct()
    grid = spark.range(1).select(F.explode(times).alias("minute")).crossJoin(services)
    limits = F.create_map(*(F.lit(x) for pair in CPU_LIMITS.items() for x in pair))
    order = Window.partitionBy("service").orderBy("minute")
    now, usual = order.rowsBetween(1 - MINUTES, 0), order.rowsBetween(*USUAL)
    latest = order.rowsBetween(-2, 0)
    rank = f"greatest({FEW}, CAST(ceil(calls / 100) AS INT))"  # p99, but never the only slow call
    return (
        grid.join(seen, ["service", "minute"], "left")
        .join(resources, ["service", "minute"], "left")
        .withColumns(
            {
                "calls": F.coalesce(F.sum("n").over(now), F.lit(0)),
                "traces": F.coalesce(F.sum("users").over(now), F.lit(0)),
                "failed": F.coalesce(F.sum("bad").over(now), F.lit(0)),
                "waited": F.sort_array(F.flatten(F.collect_list("waits").over(now)), asc=False),
                "restarted": F.max("restarts").over(latest) - F.min("restarts").over(latest),
                "used": F.try_divide("memory", "memory_limit"),
                "cpu_limit": F.try_element_at(limits, "service"),
            }
        )
        .withColumn("wait", F.expr(f"try_element_at(waited, {rank})"))
        .withColumns(
            {
                "usual_traces": F.percentile("traces", F.lit(0.5)).over(usual),
                "usual_wait": F.percentile("wait", F.lit(0.5)).over(usual),
                "usual_used": F.percentile("used", F.lit(0.5)).over(usual),
                "all_calls": F.sum("calls").over(Window.partitionBy("minute")),
            }
        )
        .drop("waited", "waits")
    )


def firing(found: DataFrame) -> DataFrame:
    """From minutes in which a rule holds to alerts with a start and an end."""
    each = F.explode(
        F.array(
            *(
                F.struct(
                    F.lit(name).alias("name"),
                    F.lit(rule.severity).alias("severity"),
                    F.lit(rule.holds).alias("holds"),
                    F.expr(f"coalesce({rule.condition}, false)").alias("true_now"),
                    F.format_string(rule.text, F.expr(f"CAST({rule.value} AS DOUBLE)")).alias(
                        "text"
                    ),
                )
                for name, rule in RULES.items()
            )
        )
    )
    order = Window.partitionBy("service", "name").orderBy("minute")
    before = F.lag("true_now", 1, False).over(order)
    return (
        found.select("service", "minute", each.alias("rule"))
        .select("service", "minute", "rule.*")
        .withColumn("fires", F.col("true_now") & (~F.col("holds") | before))
        .withColumn("begins", F.col("fires") & ~F.lag("fires", 1, False).over(order))
        .withColumn("number", F.count_if("begins").over(order))
        .where("fires")
        .groupBy("service", "name", "severity", "number")
        .agg(
            # a minute can be judged when it is over
            (F.min("minute") + F.expr("INTERVAL 1 MINUTE")).alias("starts_at"),
            (F.max("minute") + F.expr("INTERVAL 2 MINUTES")).alias("ends_at"),
            F.min_by("text", "minute").alias("text"),
        )
        .withColumn("summary", F.concat_ws(": ", "service", "text"))
    )


def fact_alert(spark: SparkSession, day: date) -> dict[str, int]:
    """The alerts that started on a day. Load the day after it first, to see how they end."""
    ensure(spark, FACT_ALERT, ALERTS, "day")
    start = datetime(day.year, day.month, day.day, tzinfo=UTC)
    begin, end = start - BEFORE, start + timedelta(days=1) + AFTER
    calls, metrics = (
        spark.table(table).where(
            F.col("day").between(begin.date(), end.date())
            & (F.col("source") == GENERATOR)
            & (F.col("time") >= begin)
            & (F.col("time") < end)
        )
        for table in (STG_CALLS, STG_METRICS)
    )
    marked = F.sha2(F.concat_ws("\0", "name", "service"), 256)
    found = firing(signals(as_known(calls), metrics, begin, end)).select(
        *("name", "service", "severity", "summary", "starts_at", "ends_at"),
        F.col("starts_at").alias("known_at"),
        F.substring(marked, 1, 16).alias("fingerprint"),
        F.lit(None).cast("string").alias("bridge_incident"),
        F.lit(GENERATOR).alias("source"),
        F.to_date("starts_at").alias("day"),
    )
    if spark.catalog.tableExists(RAW_ALERTS):
        found = found.union(
            spark.table(RAW_ALERTS).select(
                *("name", "service", "severity", "summary", "starts_at", "ends_at"),
                *("received_at", "fingerprint", "incident_id"),
                F.lit(SHOP),
                F.to_date("starts_at"),
            )
        )
    mine = found.where(F.col("day") == day)
    replace(mine.coalesce(1).sortWithinPartitions("starts_at", "name"), FACT_ALERT, day=str(day))
    return {"rows": spark.table(FACT_ALERT).where(F.col("day") == day).count()}


def incidents(source: str, alerts: Iterable[tuple[datetime, Alert]], calls: Set[Call]) -> list[Row]:
    """One row per incident, as alert-bridge would file these alerts when it gets to know them."""
    found: dict[str, list[Alert]] = {}
    opened: dict[str, datetime] = {}
    for known_at, alert in sorted(
        alerts, key=lambda each: (each[0], each[1].starts_at, each[1].service, each[1].name)
    ):
        open_ones = [
            dataclasses.replace(member, incident=name)
            for name, members in found.items()
            if opened[name] > known_at - OPEN_FOR
            for member in members
        ]
        for change in file_alerts([*open_ones, alert], (), calls, NEAR):
            name = change.id or f"{known_at:%Y%m%dT%H%M%S.%f}/{alert.fingerprint}"
            opened.setdefault(name, known_at)
            found.setdefault(name, []).extend(change.alerts)
            for merged in change.merged:
                del found[merged]
    return [_row(source, members) for members in found.values()]


def _row(source: str, alerts: Iterable[Alert]) -> Row:
    """An incident with its alerts in order of time."""
    ordered = sorted(alerts, key=lambda a: (a.starts_at, a.service, a.name))
    first, ends = ordered[0], [a.ends_at for a in ordered if a.ends_at]
    return Row(
        incident_id=f"{source}-{first.starts_at:%Y%m%dT%H%M%S}-{first.service}",
        opened_at=first.starts_at,
        ended_at=max(ends) if len(ends) == len(ordered) else None,
        severity=min(a.severity for a in ordered),  # critical before warning
        first_service=first.service,
        services=sorted({a.service for a in ordered}),
        alerts=[(a.name, a.service, a.starts_at) for a in ordered],
        source=source,
        day=first.starts_at.date(),
    )


def fact_incident(spark: SparkSession, _: date) -> dict[str, int]:
    """All incidents at once, so that one around midnight stays whole.

    The services that call each other come from all days: the shop had alerts before its spans
    were kept.
    """
    ensure(spark, FACT_INCIDENT, INCIDENTS)
    alerts: dict[str, list[tuple[datetime, Alert]]] = {GENERATOR: [], SHOP: []}
    for row in spark.table(FACT_ALERT).collect():
        start = row.starts_at.astimezone(UTC)
        end = row.ends_at.astimezone(UTC) if row.ends_at else None
        alert = Alert(row.name, row.service, row.severity, row.summary, start, end)
        alerts[row.source].append((row.known_at.astimezone(UTC), alert))
    pairs = spark.table(SERVICE_DEPENDENCY_EDGE).select("source", "caller", "service").distinct()
    calls: dict[str, set[Call]] = {GENERATOR: set(), SHOP: set()}
    for source, caller, service in pairs.collect():
        calls[source].add((caller, service))
    rows = [row for source in alerts for row in incidents(source, alerts[source], calls[source])]
    schema = spark.table(FACT_INCIDENT).schema
    frame = spark.createDataFrame(rows, schema)
    replace(frame.coalesce(1).sortWithinPartitions("opened_at"), FACT_INCIDENT)
    return {"rows": len(rows)}
