"""Measure the join with a very active user on the cluster, and keep Spark's event logs.

`uv run python -m scripts.skew 2026-11-02 2026-11-04 docs/evidence/P2-05`
"""

import base64
import gzip
import json
import sys
from collections import defaultdict
from collections.abc import Iterable
from pathlib import Path
from statistics import median
from typing import Any, NamedTuple

from lakehouse.submit import pod, run


class Stage(NamedTuple):
    """The join, seen from its tasks. Each task works on one partition."""

    tasks: int
    largest: int
    median: float
    longest_s: float
    all_s: float


def join_stage(events: Iterable[str]) -> Stage:
    """The stage in Spark's event log that worked longest on shuffled rows."""
    stages: dict[int, list[tuple[int, int]]] = defaultdict(list)
    for event in map(json.loads, events):
        if event["Event"] == "SparkListenerTaskEnd" and (metrics := event.get("Task Metrics")):
            rows = metrics["Shuffle Read Metrics"]["Total Records Read"]
            stages[event["Stage ID"]].append((rows, metrics["Executor Run Time"]))
    shuffled = [tasks for tasks in stages.values() if any(rows for rows, _ in tasks)]
    tasks = max(shuffled, key=lambda found: sum(ms for _, ms in found))
    rows, times = zip(*tasks, strict=True)
    return Stage(len(tasks), max(rows), median(rows), max(times) / 1000, sum(times) / 1000)


def main() -> None:
    """Run the pod, write one event log per way, and print a table."""
    first, last, folder = sys.argv[1:]
    manifest = pod(["bronze", "--day", first])
    args: list[str] = manifest["spec"]["containers"][0]["args"]
    place = next(n for n, arg in enumerate(args) if arg.endswith("/main.py"))
    args[place:] = [args[place].replace("main.py", "skew.py"), first, last]
    log: list[str] = []
    if run(manifest, log.append):
        sys.exit("\n".join(log[-30:]))
    print("| Way | Requests | Seconds | Tasks | Largest | Median | Longest task | All tasks |")
    print("|---|---|---|---|---|---|---|---|")
    for found in (json.loads(line) for line in log if line.startswith('{"way"')):
        report(found, Path(folder))


def report(found: dict[str, Any], folder: Path) -> None:
    """One way: its event log as a file, and its line of the table."""
    content = base64.b64decode(found["events"])
    seconds = "{} ({} to {})".format(
        median(found["seconds"]), min(found["seconds"]), max(found["seconds"])
    )
    line = f"| {found['way']} | {found['requests']} | {seconds} |"
    if found["way"] == "broadcast":  # has no partitions by user
        print(f"{line} | | | | |")
        return
    (folder / f"skew-{found['way']}.jsonl.gz").write_bytes(content)
    stage = join_stage(gzip.decompress(content).decode().splitlines())
    print(
        f"{line} {stage.tasks} | {stage.largest} | {stage.median:.0f} "
        f"| {stage.longest_s:.1f} s | {stage.all_s:.1f} s |"
    )


if __name__ == "__main__":
    main()
