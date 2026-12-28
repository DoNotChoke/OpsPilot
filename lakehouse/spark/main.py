"""What spark-submit runs: `main.py JOB... --day 2026-09-21 [--days 3]`."""

import argparse
import json
import time
from collections.abc import Callable, Sequence
from datetime import date, timedelta

from pyspark.sql import SparkSession

from lakehouse.spark.bronze import raw_spans
from lakehouse.spark.gold import fact_service_minute
from lakehouse.spark.session import start
from lakehouse.spark.silver import stg_spans

Job = Callable[[SparkSession, date], dict[str, int]]
# A job is named after the table that it fills. In this order each finds what it reads.
JOBS: dict[str, Job] = {
    "raw_spans": raw_spans,
    "stg_spans": stg_spans,
    "fact_service_minute": fact_service_minute,
}


def arguments(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """Which jobs, and for which days."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("jobs", nargs="+", choices=JOBS, metavar="JOB")
    parser.add_argument("--day", type=date.fromisoformat, required=True)
    parser.add_argument("--days", type=int, default=1)
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> None:
    """Run each job for all days, then the next job. Prints one line of JSON per job and day."""
    args = arguments(argv)
    spark = start()
    for name in args.jobs:
        for day in (args.day + timedelta(days=n) for n in range(args.days)):
            begin = time.monotonic()
            found = JOBS[name](spark, day)
            seconds = round(time.monotonic() - begin, 1)
            print(
                json.dumps({"job": name, "day": str(day), **found, "seconds": seconds}), flush=True
            )
    spark.stop()


if __name__ == "__main__":
    main()
