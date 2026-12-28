"""Reads what the shop sent in the last minutes, with the tools in the broker's pod."""

import json
import subprocess
from collections.abc import Iterator
from datetime import datetime
from typing import Any

from scripts.kafka_smoke import BOOTSTRAP, CONTEXT, kafka


def _offsets(topic: str, moment: str) -> dict[int, int]:
    """Position in each partition at a time in ms, or `latest`; -1 if nothing came after it."""
    lines = kafka("kafka-get-offsets", "--topic", topic, "--time", moment).split()
    return {int(p): int(offset or -1) for _, p, offset in (line.split(":") for line in lines)}


def messages(topic: str, since: datetime, until: datetime) -> Iterator[dict[str, Any]]:
    """All messages that arrived in this time, one partition after the other."""
    first, last = (_offsets(topic, str(int(t.timestamp() * 1000))) for t in (since, until))
    for partition, newest in _offsets(topic, "latest").items():
        end = last[partition] if last[partition] >= 0 else newest
        count = end - first[partition]
        if first[partition] < 0 or count <= 0:
            continue
        tool = ["/opt/kafka/bin/kafka-console-consumer.sh", "--bootstrap-server", BOOTSTRAP]
        place = ["--topic", topic, "--partition", str(partition)]
        place += ["--offset", str(first[partition]), "--max-messages", str(count)]
        pod = ["kubectl", "--context", CONTEXT, "-n", "kafka", "exec", "events-broker-0"]
        pod += ["-c", "kafka", "--", "env", "KAFKA_HEAP_OPTS=-Xmx96m"]
        command = [*pod, *tool, *place, "--timeout-ms", "20000"]
        with subprocess.Popen(
            command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
        ) as process:
            assert process.stdout is not None
            read = 0
            for line in process.stdout:
                read += 1
                yield json.loads(line)
        if read != count:
            raise RuntimeError(f"{topic}/{partition}: {read} of {count} messages arrived")
