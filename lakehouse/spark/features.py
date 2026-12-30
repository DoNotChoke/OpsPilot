"""Features: what was known about a service at a moment, and about the suspects of an incident.

Nothing here may look into the future. So a record counts from the minute in which it became known,
and one that comes more than two minutes late counts nowhere; Flink does the same (P2-07).
What each feature means is in contracts/features/, which also gives the columns of the tables.
"""

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from pyspark.sql import Column, DataFrame, SparkSession, Window
from pyspark.sql import functions as F

from lakehouse.spark.alerts import FACT_ALERT, FACT_INCIDENT, FEW, gauges
from lakehouse.spark.calls import LATE, STG_CALLS, TARGET, as_known, known_at
from lakehouse.spark.session import SCALE, ensure, replace
from lakehouse.spark.silver import STG_CHANGES, STG_LOGS, STG_METRICS, STG_SPANS
from services.common.requests import OPEN_CALL

CONTRACTS = Path(__file__).resolve().parents[2] / "contracts/features"
LOG_TEMPLATES = "lake.silver.log_templates"
FEAT_SERVICE_WINDOW = "lake.features.feat_service_window"
FEAT_INCIDENT_CANDIDATE = "lake.features.feat_incident_candidate"
TEMPLATES = """
    source string COMMENT 'generator or shop', service string, template_id string,
    first_at timestamp COMMENT 'When this service was first known to write it', message string
"""
WINDOWS = (5, 15, 60)  # minutes
USUAL = 60  # minutes before a window that it is compared with
ENOUGH = 10  # spans in that time, below which a ratio says nothing
CHANGED = timedelta(hours=12)  # older changes do not count
SOON = 10  # minutes after a change in which trouble is blamed on it
OUTSIDE = "load-generator"  # not a part of the shop, so never a suspect
WAIT = timedelta(minutes=2)  # after the first alert, as the commander of the agents does
KEY = ["source", "service", "minute"]


def contract(name: str) -> dict[str, Any]:
    """What contracts/features/ says about a table."""
    found: dict[str, Any] = json.loads((CONTRACTS / f"{name}.json").read_text())
    return found


def features(name: str) -> dict[str, str]:
    """The names of all features of a table with their types, one for each window."""
    found = contract(name)
    own = {
        each["name"] + ending: each["type"]
        for each in found["features"]
        for ending in ([f"_{w}m" for w in found["windows"]] if each.get("windows") else [""])
    }
    return own | (features(found["includes"]) if "includes" in found else {})


def columns(name: str) -> str:
    """The columns of a table in SQL."""
    keys = {each["name"]: each["type"] for each in contract(name)["keys"]}
    return ", ".join(f"{key} {kind}" for key, kind in (keys | features(name)).items())


def live(rows: DataFrame, start: str = "time", duration_ms: str = "0D") -> DataFrame:
    """Rows with the minute in which they became known, without those that came too late."""
    end = f"{start} + make_dt_interval(0, 0, 0, {duration_ms} / 1000)"
    return (
        rows.withColumn("known_at", F.expr(known_at(start, duration_ms)))
        .where(f"known_at <= {end} + {LATE}")
        .withColumn("minute", F.date_trunc("minute", "known_at"))
    )


def log_templates(spark: SparkSession, _: date) -> dict[str, int]:
    """When each service wrote each template of a log message for the first time."""
    ensure(spark, LOG_TEMPLATES, TEMPLATES)
    rows = first_seen(spark.table(STG_LOGS))
    replace(rows.coalesce(1).sortWithinPartitions("source", "first_at"), LOG_TEMPLATES)
    return {"rows": spark.table(LOG_TEMPLATES).count()}


def first_seen(logs: DataFrame) -> DataFrame:
    """One row per source, service and template."""
    return (
        live(logs.where("template_id IS NOT NULL"))
        .groupBy("source", "service", "template_id")
        .agg(F.min("known_at").alias("first_at"), F.min_by("message", "known_at").alias("message"))
    )


def _spans(spans: DataFrame, lists_from: datetime) -> DataFrame:
    """Per minute: requests to a service, its own calls, and the calls that name it."""
    asked = F.expr(f"if(kind IN ('client', 'producer'), {TARGET}, NULL)")
    failed = F.expr("status = 'error'").alias("failed")
    sides = F.array(
        F.struct("service", F.expr("if(kind = 'server', 'in', 'out')").alias("side"), failed),
        F.struct(asked.alias("service"), F.lit("asked").alias("side"), failed),
    )
    took = F.when((F.col("side.side") == "in") & (F.col("minute") >= lists_from), F.col("took"))
    counts = [
        F.count_if((F.col("side.side") == side) & (F.lit(True) if ok else F.col("side.failed")))
        for side in ("in", "out", "asked")
        for ok in (True, False)
    ]
    called = spans.where("kind IN ('server', 'client', 'producer')").where(
        ~F.col("name").endswith(OPEN_CALL)
    )
    names = ("n", "n_bad", "outgoing", "outgoing_bad", "asked", "asked_bad")
    return (
        live(called, "start_time", "duration_ms")
        .select(
            "source", "minute", F.col("duration_ms").alias("took"), F.explode(sides).alias("side")
        )
        .where("side.service <> ''")
        .groupBy("source", F.col("side.service").alias("service"), "minute")
        .agg(
            *(count.alias(name) for count, name in zip(counts, names, strict=True)),
            F.collect_list(took).alias("took"),
        )
    )


def _minutes(
    tables: dict[str, DataFrame], begin: datetime, end: datetime, lists_from: datetime
) -> DataFrame:
    """Every minute of every service, with the sums of what became known in it."""
    logs = live(tables["logs"]).where("service IS NOT NULL").groupBy(*KEY)
    fresh = tables["templates"].withColumn("minute", F.date_trunc("minute", "first_at"))
    changes = live(tables["changes"].where("kind IN ('deploy', 'config', 'scale')"))
    parts = [
        _spans(tables["spans"], lists_from),
        gauges(live(tables["metrics"]), *KEY).withColumn("measured", F.lit(1)),
        logs.agg(
            F.count("*").alias("logs"),
            F.count_if(F.col("level").isin("error", "fatal")).alias("error_logs"),
        ),
        fresh.groupBy(*KEY).agg(F.count("*").alias("fresh")),
        changes.withColumn("service", F.col("target"))
        .groupBy(*KEY)
        .agg(F.max("known_at").alias("changed")),
    ]
    inside = (F.col("minute") >= begin) & (F.col("minute") < end)
    parts = [part.where(inside) for part in parts]
    services = parts[0].select("source", "service")
    for part in parts[1:]:
        services = services.union(part.select("source", "service"))
    times = F.sequence(F.lit(begin), F.lit(end - timedelta(minutes=1)), F.expr("INTERVAL 1 MINUTE"))
    grid = services.distinct().withColumn("minute", F.explode(times))
    for part in parts:
        grid = grid.join(part, KEY, "left")
    first = (
        tables["templates"]
        .groupBy("source", "service")
        .agg(F.min("first_at").alias("logging_since"))
    )
    return grid.join(F.broadcast(first), ["source", "service"], "left")


def _p95(lists: Column) -> Column:
    """The value at the nearest rank; NULL without values."""
    ordered = F.sort_array(F.flatten(lists))
    return F.try_element_at(
        ordered, F.greatest(F.lit(1), F.ceil(F.size(ordered) * F.lit(0.95)).cast("int"))
    )


def _window(size: int) -> dict[str, Column]:
    """All features that cover the last minutes."""
    order = Window.partitionBy("source", "service").orderBy("minute")
    now, before = order.rowsBetween(1 - size, 0), order.rowsBetween(1 - size - USUAL, -size)
    real = F.expr(f"if(source = 'generator', {1 / SCALE}D, 1D)")

    def total(name: str, frame: Any = now) -> Column:
        """Sum over a window; 0 if there is nothing."""
        return F.coalesce(F.sum(name).over(frame), F.lit(0))

    def rate(name: str, any_of: str) -> Column:
        """Per minute, as in the real shop; NULL if there was nothing for a long time."""
        there = total(any_of) + total(any_of, before) > 0
        return F.when(there, total(name) * real / size)

    took, usual = (_p95(F.collect_list("took").over(frame)) for frame in (now, before))
    cores, usual_cores = (F.avg("cpu").over(frame) for frame in (now, before))
    known_for = F.col("minute") + F.expr("INTERVAL 1 MINUTE") - F.expr("INTERVAL 24 HOURS")
    found = {
        "requests_per_min": rate("n", "n"),
        "requests_change": F.when(
            total("n", before) >= ENOUGH, total("n") / size / (total("n", before) / USUAL)
        ),
        "error_ratio": F.try_divide(total("n_bad"), total("n")),
        "p95_ms": took,
        "p95_change": F.try_divide(took, usual),
        "out_error_ratio": F.try_divide(total("outgoing_bad"), total("outgoing")),
        "asked_error_ratio": F.try_divide(total("asked_bad"), total("asked")),
        "error_logs_per_min": rate("error_logs", "logs"),
        "new_templates": F.when(F.col("logging_since") <= known_for, total("fresh")),
        "pods_unready": F.max("unready").over(now),
        "restarts": F.max("restarts").over(now) - F.min("restarts").over(now),
        "cpu_cores": cores,
        "cpu_change": F.try_divide(cores, usual_cores),
        "memory_share": F.max(F.try_divide("memory", "memory_limit")).over(now),
    }
    return {f"{name}_{size}m": column for name, column in found.items()}


def _changes(minutes: DataFrame) -> DataFrame:
    """Trouble in each minute, the last change before it, and whether trouble began soon after."""
    order = Window.partitionBy("source", "service").orderBy("minute")
    last = order.rowsBetween(-4, 0)

    def many(bad: str, count: str) -> Column:
        """More than a few and more than 5% in five minutes, as in the alert for errors."""
        failed = F.coalesce(F.sum(bad).over(last), F.lit(0))
        share = F.try_divide(failed, F.sum(count).over(last))
        return (failed >= FEW) & F.coalesce(share > 0.05, F.lit(False))

    down = F.coalesce(F.col("unready") > 0, F.lit(False))
    trouble = many("n_bad", "n") | many("asked_bad", "asked")
    moment = F.col("minute") + F.expr("INTERVAL 1 MINUTE")
    since = (F.unix_micros(moment) - F.unix_micros("last_change")) / 60e6
    same = Window.partitionBy("source", "service", "last_change").orderBy("minute")
    return (
        minutes.withColumn("unready", F.expr("greatest(desired - available, waiting, 0D)"))
        .withColumn("in_trouble", trouble | (down & F.lag(down, 1, False).over(order)))
        .withColumn("begins", F.col("in_trouble") & ~F.lag("in_trouble", 1, False).over(order))
        .withColumn("last_change", F.last("changed", ignorenulls=True).over(order))
        .withColumn("since", since)
        .withColumn("blamed", F.max(F.expr(f"begins AND since <= {SOON}")).over(same))
        .withColumns(
            {
                "minutes_since_change": F.expr(
                    f"if(since <= {CHANGED.seconds // 60}, since, NULL)"
                ),
                "trouble_after_change": F.expr(
                    f"if(since <= {CHANGED.seconds // 60}, blamed, NULL)"
                ),
            }
        )
        .drop("since")
    )


def service_windows(tables: dict[str, DataFrame], begin: datetime, end: datetime) -> DataFrame:
    """The features at every minute from begin to end, for services that did something lately."""
    longest = max(WINDOWS) + USUAL
    lists_from = begin - timedelta(minutes=longest + 1)
    start = begin - CHANGED - timedelta(minutes=SOON)
    changes = _changes(_minutes(tables, start, end, lists_from))
    lately = Window.partitionBy("source", "service").orderBy("minute").rowsBetween(1 - longest, 0)
    active = F.expr(
        "coalesce(n, 0) + coalesce(outgoing, 0) + coalesce(asked, 0) +"
        " coalesce(logs, 0) + coalesce(measured, 0)"
    )
    windows = {name: column for size in WINDOWS for name, column in _window(size).items()}
    found = changes.where(F.col("minute") >= lists_from).withColumns(
        {**windows, "active": F.sum(active).over(lately)}
    )
    moment = F.col("minute") + F.expr("INTERVAL 1 MINUTE")
    return (
        found.where("active > 0")
        .withColumn("moment", moment)
        .withColumn("day", F.to_date("moment"))
        .where((F.col("moment") >= begin) & (F.col("moment") < end))
        .select("service", "moment", "source", "day", *features("feat_service_window"))
    )


def feat_service_window(spark: SparkSession, day: date) -> dict[str, int]:
    """The features of all services at every minute of a day. Only needs the day before it."""
    ensure(spark, FEAT_SERVICE_WINDOW, columns("feat_service_window"), "day")
    begin = datetime(day.year, day.month, day.day, tzinfo=UTC)
    names = {"spans": STG_SPANS, "logs": STG_LOGS, "metrics": STG_METRICS, "changes": STG_CHANGES}
    tables = {
        name: spark.table(table).where(F.col("day").between(day - timedelta(days=1), day))
        for name, table in names.items()
    }
    tables["templates"] = spark.table(LOG_TEMPLATES)
    rows = service_windows(tables, begin, begin + timedelta(days=1))
    ordered = rows.coalesce(1).sortWithinPartitions("service", "moment")
    replace(ordered, FEAT_SERVICE_WINDOW, day=str(day))
    return {"rows": spark.table(FEAT_SERVICE_WINDOW).where(F.col("day") == day).count()}


def candidates(incidents: DataFrame, alerts: DataFrame, calls: DataFrame) -> DataFrame:
    """The suspects of each incident, and where they stand among the services with an alert."""
    member = F.explode("alerts").alias("alert")
    mine = (
        incidents.select("incident_id", "source", "day", member)
        .select("incident_id", "source", "day", "alert.*")
        .join(
            alerts.select("source", "name", "service", "starts_at", "severity", "known_at"),
            ["source", "name", "service", "starts_at"],
        )
        .withColumn("first", F.min("known_at").over(Window.partitionBy("incident_id")))
        .withColumn(
            "moment", F.expr(f"first + INTERVAL {WAIT.seconds} SECONDS + INTERVAL 1 MINUTE")
        )
        .withColumn("moment", F.expr("date_trunc('minute', moment - INTERVAL 1 MICROSECOND)"))
        .where("known_at < moment")
    )
    alerted = mine.groupBy("incident_id", "source", "day", "moment", "service").agg(
        F.count("*").alias("alerts"),
        F.count_if(F.col("severity") == "critical").alias("critical_alerts"),
        F.min("known_at").alias("first"),
    )
    rank = F.rank().over(Window.partitionBy("incident_id").orderBy("first")).cast("bigint")
    alerted = alerted.withColumn("alert_rank", rank).drop("first")
    which = alerted.select("incident_id", "source", "day", "moment").distinct()
    lately = (F.col("time") < F.col("moment")) & (
        F.col("time") >= F.col("moment") - F.expr("INTERVAL 1 HOUR")
    )
    pairs = (
        as_known(calls)
        .withColumnsRenamed({"service": "called", "source": "from"})
        .join(F.broadcast(which), (F.col("from") == F.col("source")) & lately)
        .select("incident_id", "caller", "called")
        .distinct()
    )
    bad = alerted.select("incident_id", F.col("service").alias("other"), F.lit(1).alias("bad"))

    def around(me: str, other: str, name: str) -> DataFrame:
        """How many neighbours in one direction a service has, and how many have an alert."""
        return (
            pairs.select("incident_id", F.col(me).alias("service"), F.col(other).alias("other"))
            .join(bad, ["incident_id", "other"], "left")
            .groupBy("incident_id", "service")
            .agg(F.count("*").alias(name), F.count("bad").alias(f"{name}_alerted"))
        )

    near = around("called", "caller", "callers").join(
        around("caller", "called", "callees"), ["incident_id", "service"], "full"
    )
    zeros = ["alerts", "critical_alerts", "callers", "callers_alerted", "callees"]
    return (
        alerted.drop("source", "day", "moment")
        .join(near, ["incident_id", "service"], "full")
        .fillna(0, [*zeros, "callees_alerted"])
        .where((F.col("alerts") > 0) | (F.col("callers_alerted") + F.col("callees_alerted") > 0))
        .where(F.col("service") != OUTSIDE)
        .join(which, "incident_id")
    )


def feat_incident_candidate(spark: SparkSession, day: date) -> dict[str, int]:
    """The suspects of the incidents that opened on a day, with all that was known about them."""
    ensure(spark, FEAT_INCIDENT_CANDIDATE, columns("feat_incident_candidate"), "day")
    around = F.col("day").between(day - timedelta(days=1), day + timedelta(days=1))
    found = candidates(
        spark.table(FACT_INCIDENT).where(F.col("day") == day),
        spark.table(FACT_ALERT).where(around),
        spark.table(STG_CALLS).where(around),
    )
    windows = spark.table(FEAT_SERVICE_WINDOW).where(around).drop("day")
    rows = found.join(windows, ["source", "service", "moment"], "left").select(
        *spark.table(FEAT_INCIDENT_CANDIDATE).columns
    )
    ordered = rows.coalesce(1).sortWithinPartitions("incident_id", "service")
    replace(ordered, FEAT_INCIDENT_CANDIDATE, day=str(day))
    here = spark.table(FEAT_INCIDENT_CANDIDATE).where(F.col("day") == day)
    return {"rows": here.count(), "incidents": here.select("incident_id").distinct().count()}
