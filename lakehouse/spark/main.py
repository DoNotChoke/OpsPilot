"""What spark-submit runs: `main.py JOB... --day 2026-09-21 [--days 3]`."""

import argparse
import json
import os
import time
from collections.abc import Callable, Sequence
from datetime import date, timedelta
from functools import partial

from pyspark.sql import SparkSession

from lakehouse.spark.alerts import fact_alert, fact_incident
from lakehouse.spark.bronze import RAW, raw, raw_shop
from lakehouse.spark.calls import service_dependency_edge, stg_calls
from lakehouse.spark.dim_service import dim_service
from lakehouse.spark.features import (
    feat_incident_candidate,
    feat_service_window,
    log_templates,
)
from lakehouse.spark.gold import fact_deployment, fact_service_minute
from lakehouse.spark.reconcile import reconcile
from lakehouse.spark.reconcile_features import reconcile_features
from lakehouse.spark.session import start
from lakehouse.spark.silver import STAGES, stage

Job = Callable[[SparkSession, date], dict[str, int]]
BRONZE: dict[str, Job] = {
    table.rpartition(".")[2]: partial(raw, topic=topic) for topic, table in RAW.items()
}
SILVER: dict[str, Job] = {
    **{table.rpartition(".")[2]: partial(stage, table=table) for table in STAGES},
    "stg_calls": stg_calls,
    "dim_service": dim_service,
    "log_templates": log_templates,
}
GOLD: dict[str, Job] = {
    "fact_service_minute": fact_service_minute,
    "fact_deployment": fact_deployment,
    "service_dependency_edge": service_dependency_edge,
    "fact_alert": fact_alert,
    "fact_incident": fact_incident,
}
FEATURES: dict[str, Job] = {
    "feat_service_window": feat_service_window,
    "feat_incident_candidate": feat_incident_candidate,
}
KAFKA = "raw_shop"  # fills all tables of bronze
ONCE = {KAFKA, "dim_service", "log_templates", "fact_incident"}  # these have no day
LAYERS = {"bronze": BRONZE, "silver": SILVER, "gold": GOLD, "features": FEATURES}
# A job is named after the table that it fills. In this order each finds what it reads.
JOBS: dict[str, Job] = {
    KAFKA: lambda spark, _: raw_shop(spark, os.environ["KAFKA_SERVERS"]),
    **BRONZE,
    **SILVER,
    **GOLD,
    **FEATURES,
    "reconcile": reconcile,
    "reconcile_features": reconcile_features,
}


def arguments(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """Which jobs, and for which days."""
    parser = argparse.ArgumentParser(description=__doc__)
    names = [*LAYERS, *JOBS]
    parser.add_argument("jobs", nargs="+", choices=names, metavar="JOB")
    parser.add_argument("--day", type=date.fromisoformat, required=True)
    parser.add_argument("--days", type=int, default=1)
    args = parser.parse_args(argv)
    args.jobs = [job for name in args.jobs for job in LAYERS.get(name, [name])]
    return args


def main(argv: Sequence[str] | None = None) -> None:
    """Run each job for all days, then the next job. Prints one line of JSON per job and day."""
    args = arguments(argv)
    spark = start()
    for name in args.jobs:
        for day in (args.day + timedelta(days=n) for n in range(1 if name in ONCE else args.days)):
            begin = time.monotonic()
            found = JOBS[name](spark, day)
            seconds = round(time.monotonic() - begin, 1)
            print(
                json.dumps({"job": name, "day": str(day), **found, "seconds": seconds}), flush=True
            )
    spark.stop()


if __name__ == "__main__":
    main()
