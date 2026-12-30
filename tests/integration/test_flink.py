"""The jobs of Flink on the real cluster, through a crash of the TaskManager (P2-07). 8 minutes.

One story for all tests: a second job reads topics made for this test, and in the middle of it the
pod that runs all jobs is killed. What `red_metrics` of the shop writes is compared with Kafka.
"""

import json
import subprocess
import time
import uuid
from collections import defaultdict
from collections.abc import Callable, Iterator
from functools import partial
from typing import Any, NamedTuple

import pytest

from lakehouse.trino import connect
from scripts.kafka_smoke import kafka
from scripts.topics import problems
from streaming.flink import submit
from streaming.flink.red_metrics.red import LATE, MINUTE, Red, read, red
from tests.integration.support import KUBECTL, eventually, http, kubectl_json, port_forward, prom
from tests.test_red_metrics import message, span

pytestmark = pytest.mark.integration

NS, SPANS, FEATURES = "lakehouse", "otel.spans", "features.service_window"
ACCOUNT = f"system:serviceaccount:{NS}:flink"


class Message(NamedTuple):
    """A message with the place and time that Kafka gave it."""

    partition: int
    offset: int
    came: int
    value: str


class Story(NamedTuple):
    """What the tests look at afterwards."""

    minute: int  # the one that the probe wrote about
    killed: int
    features: list[Any]
    dead: list[Any]
    rows: list[list[Any]]
    restored: dict[str, int]  # how often a job was restored, before and after


def now() -> int:
    """The time in ms, as in Kafka."""
    return time.time_ns() // 1_000_000


def table(prefix: str = "") -> str:
    """The table of a job, as in `job.py`, which needs PyFlink."""
    return f"lake.gold.{prefix.replace('.', '_')}stream_service_minute"


def query(statement: str) -> list[list[Any]]:
    """One statement in Trino as admin."""
    with connect() as sql:
        return sql(statement)


def wait_until(moment: int) -> None:
    """Sleep to a time in ms."""
    time.sleep(max(0, moment - now()) / 1000)


def send(topic: str, *messages: str) -> None:
    """Write messages to a topic."""
    kafka("kafka-console-producer", "--topic", topic, stdin="".join(f"{m}\n" for m in messages))


def values(topic: str) -> list[Any]:
    """All messages of a small topic with one partition."""
    [end] = kafka("kafka-get-offsets", "--topic", topic).split()
    limit = ["--max-messages", end.rpartition(":")[2], "--timeout-ms", "20000"]
    shown = ["--formatter-property", "print.key=true"]
    lines = kafka("kafka-console-consumer", "--topic", topic, "--from-beginning", *limit, *shown)
    return [(line.split("\t")[0], json.loads(line.split("\t")[1])) for line in lines.splitlines()]


def since(moment: int) -> list[Message]:
    """The messages of the shop's spans from a time to now."""

    def offsets(when: str) -> dict[int, int]:
        """The offset of each partition at a time."""
        lines = kafka("kafka-get-offsets", "--topic", SPANS, "--time", when).split()
        return {int(line.split(":")[1]): int(line.split(":")[2]) for line in lines}

    found, start, end = [], offsets(str(moment)), offsets("latest")
    parts = [a for name in ("timestamp", "partition", "offset") for a in (f"print.{name}=true",)]
    shown = [arg for part in parts for arg in ("--formatter-property", part)]
    for partition, first in start.items():
        place = ["--partition", str(partition), "--offset", str(first)]
        limit = ["--max-messages", str(end[partition] - first), "--timeout-ms", "20000"]
        lines = kafka("kafka-console-consumer", "--topic", SPANS, *place, *limit, *shown)
        for line in lines.splitlines():
            came, _, offset, value = line.split("\t")
            found.append(
                Message(partition, int(offset.split(":")[1]), int(came.split(":")[1]), value)
            )
    return found


def jobs(url: str) -> dict[str, dict[str, Any]]:
    """The running jobs by name, with the counts of their checkpoints."""
    running = [j for j in http(f"{url}/jobs/overview")["jobs"] if j["state"] == "RUNNING"]
    return {j["name"]: http(f"{url}/jobs/{j['jid']}/checkpoints")["counts"] for j in running}


def watch(check: Callable[[dict[str, dict[str, Any]]], bool], timeout: int = 240) -> dict[str, Any]:
    """Wait for something about the running jobs. A dead pod also ends the forwarding."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with port_forward(NS, {"flink-rest": 8081}) as urls:
                found = jobs(urls["flink-rest"])
            if check(found):
                return found
        except OSError:
            pass
        time.sleep(3)
    pytest.fail("the jobs of Flink are not in the state that the test waits for")


@pytest.fixture(scope="module", autouse=True)
def deployed() -> None:
    """All of this needs profile data-stream."""
    if not kubectl_json(NS, "get", "pods", "-l", "app=flink")["items"]:
        pytest.skip("Flink is not running: make up PROFILE=data-stream")


@pytest.fixture(scope="module")
def story() -> Iterator[Story]:
    """The probe tells a minute, the TaskManager dies, and more spans come for the same minute."""
    prefix = f"probe_{uuid.uuid4().hex[:6]}."
    topics = [prefix + name for name in (SPANS, f"{SPANS}.dlq", FEATURES)]
    name = prefix.strip(".").replace("_", "-")
    mine, shop = f"{prefix}red_metrics", "red_metrics"
    try:
        for topic in topics:
            kafka("kafka-topics", "--create", "--topic", topic, "--partitions", "1")
        submit.start(name, "red_metrics/job.py", prefix)
        before = watch(lambda found: {mine, shop} <= found.keys())
        minute = now() // MINUTE * MINUTE
        end = minute + MINUTE
        old = message(span(8, minute - 10 * MINUTE))
        send(topics[0], message(span(1, minute, 5)), message(span(1, minute, 5)), "{", old)
        wait_until(end + 24_000)
        tick = message(span(9, end), service="cart")
        send(topics[0], tick)
        eventually(lambda: query(f"SELECT 1 FROM {table(prefix)}"), 90)  # told and in a checkpoint
        pods = kubectl_json(NS, "get", "pods", "-l", "app=flink,component=taskmanager")["items"]
        killed = now()
        kill = ["delete", "pod", pods[0]["metadata"]["name"], "--grace-period=0", "--force"]
        subprocess.run([*KUBECTL, "-n", NS, *kill], check=True, capture_output=True)
        send(topics[0], message(span(2, minute, 45)))
        wait_until(end + LATE + 8000)
        send(topics[0], tick)
        after = watch(
            lambda found: (
                {mine, shop} <= found.keys()
                and all(found[name]["restored"] > before[name]["restored"] for name in (mine, shop))
            )
        )
        select = f"SELECT service, revision, requests, errors, p50_ms, p95_ms FROM {table(prefix)}"
        rows = eventually(
            lambda: found if len(found := query(f"{select} ORDER BY 1, 2")) == 3 else None, 150
        )
        yield Story(
            minute,
            killed,
            values(topics[2]),
            values(topics[1]),
            rows,
            {name: after[name]["restored"] - before[name]["restored"] for name in (mine, shop)},
        )
    finally:
        submit.remove(name)
        kafka("kafka-topics", "--delete", "--topic", f"{prefix.replace('.', '[.]')}.*")
        query(f"DROP TABLE IF EXISTS {table(prefix)}")


def test_late_spans_correct_their_minute_although_flink_died_in_between(story: Story) -> None:
    """The first span is only in the checkpoint when the second comes. The copy never counts."""
    [cart, first, second] = story.rows
    assert first == ["payment", 0, 1, 0, 5.0, 5.0]
    assert second == ["payment", 1, 2, 0, 25.0, 43.0]
    assert cart[:3] == ["cart", 0, 1]
    told = [value for key, value in story.features if key == "payment"]
    assert [problems(FEATURES, key, value) for key, value in story.features if value] == [
        [] for _ in story.features
    ]
    assert told[0]["features"]["requests"] == 1
    assert told[-1]["revision"] == 1 and told[-1]["features"]["requests"] == 2


def test_what_does_not_count_is_kept_with_a_reason(story: Story) -> None:
    """A span from ten minutes ago and a message that is not JSON."""
    reasons = {value["offset"]: value["reason"] for _, value in story.dead}
    assert reasons.keys() == {2, 3}
    assert reasons[2].startswith("not JSON") and reasons[3].startswith("late: 1 spans, of payment")
    for key, value in story.dead:
        assert problems(f"{SPANS}.dlq", None if key == "null" else key, value) == []


def test_no_minute_of_the_shop_is_missing_or_counted_twice(story: Story) -> None:
    """All minutes around the crash say the same as the spans in Kafka."""
    assert min(story.restored.values()) >= 1
    first = story.killed // MINUTE * MINUTE - 3 * MINUTE
    last = story.killed // MINUTE * MINUTE + MINUTE  # open at the crash, or began just after it
    wait_until(last + MINUTE + LATE + 75_000)  # closed, and in a checkpoint
    spans: dict[tuple[str, int], dict[str, tuple[float, bool]]] = defaultdict(dict)
    refused = set()
    for each in since(first - LATE):
        counted, reason = read(each.value, each.came)
        if reason:
            refused.add((each.partition, each.offset))
        for one in counted:
            if first <= one.minute <= last:
                spans[one.service, one.minute][one.id] = (one.ms, one.failed)
    expected = {place: red(found.values()) for place, found in spans.items()}
    rows = query(f"""SELECT service, CAST(to_unixtime(minute) AS bigint) * 1000, revision,
        requests, errors, p50_ms, p95_ms, p99_ms FROM {table()}
        WHERE minute BETWEEN from_unixtime({first / 1000}) AND from_unixtime({last / 1000})""")
    assert len({tuple(row[:3]) for row in rows}) == len(rows)
    found = {(row[0], row[1]): Red(*row[3:]) for row in sorted(rows, key=lambda row: row[3])}
    assert len(expected) > 20 and found == expected
    print(f"{len(found)} minutes of services, {len(refused)} messages refused")


def test_no_template_is_new_again_after_the_crash(story: Story) -> None:
    """`log_templates` went on from its checkpoint, so it still knows what it has seen."""
    killed = f"from_unixtime({story.killed / 1000})"
    after, again = 0, 0
    for _ in range(24):  # rows are visible with the next checkpoint
        [[after, again]] = query(f"""SELECT count_if(minute > {killed}),
                count_if(before.known AND told.first_at > {killed})
            FROM lake.gold.stream_template_minute told LEFT JOIN (
                SELECT DISTINCT service, template_id, true AS known
                FROM lake.gold.stream_template_minute WHERE minute < {killed} - INTERVAL '2' MINUTE
            ) before USING (service, template_id)""")
        if after > 20:
            break
        time.sleep(10)
    assert after > 20 and again == 0


def test_the_metrics_of_flink_are_in_prometheus(story: Story) -> None:
    """Checkpoints from the JobManager, and our own counter from the probe, which refused two."""
    assert len(story.dead) == 2
    queries = ['flink_jobmanager_job_numberOfCompletedCheckpoints{job_name="red_metrics"}']
    refused = "flink_taskmanager_job_task_operator_refused_messages"
    queries += [f'max_over_time({refused}{{job_name=~"probe_.*_red_metrics"}}[20m])']
    with port_forward("observability", {"kps-prometheus": 9090}) as urls:
        for query in queries:
            assert eventually(partial(prom, urls, query))


def test_nobody_else_can_give_flink_a_job() -> None:
    """Flink has no login. From change-publisher neither the jobs nor the metrics can be reached."""
    code = "import socket; socket.create_connection(('flink-rest.lakehouse', 8081), 3)"
    pod = [*KUBECTL, "-n", "opspilot", "exec", "deploy/change-publisher", "--", "python", "-c"]
    result = subprocess.run([*pod, code], capture_output=True, text=True, check=False)
    assert "timed out" in result.stderr.lower()


@pytest.mark.parametrize("what", ["create pods", "get secrets", "create deployments", "list pods"])
def test_flink_cannot_start_pods_or_read_secrets(what: str) -> None:
    """With them, a job could read the key of the truth."""
    command = [*KUBECTL, "auth", "can-i", *what.split(), "-n", NS, f"--as={ACCOUNT}"]
    assert subprocess.run(command, capture_output=True, text=True).stdout.strip() == "no"
