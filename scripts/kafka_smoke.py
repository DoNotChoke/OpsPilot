"""`make kafka-smoke`: write one message per topic, read it back and compare (P2-01).

The tools run inside the broker's pod, so nothing has to be installed or forwarded.
"""

import json
import re
import secrets
import subprocess
import sys
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from typing import Any

from scripts.topics import example, problems, registry

CONTEXT = "kind-opspilot"
BOOTSTRAP = "events-kafka-bootstrap:9092"
Sent = Mapping[str, tuple[str, Any]]


def run(command: list[str], stdin: str = "") -> str:
    """Run a command and return its output; raise with its error text if it fails."""
    result = subprocess.run(
        command, input=stdin, capture_output=True, encoding="utf-8", errors="replace", check=False
    )
    if result.returncode != 0:
        raise RuntimeError(f"{' '.join(command[:9])}: {result.stderr.strip()[-600:]}")
    return result.stdout


def kafka(tool: str, *args: str, stdin: str = "") -> str:
    """Run one of Kafka's command line tools with a small heap in the broker's pod."""
    pod = ["kubectl", "--context", CONTEXT, "-n", "kafka", "exec", "-i", "events-broker-0"]
    shell = ["-c", "kafka", "--", "env", "KAFKA_HEAP_OPTS=-Xmx96m", f"/opt/kafka/bin/{tool}.sh"]
    return run([*pod, *shell, "--bootstrap-server", BOOTSTRAP, *args], stdin)


def fresh(topic: str, now: datetime, run_id: str) -> tuple[str, Any]:
    """The example of a topic with new times, and a key or trace id that nobody used before."""
    key, message = example(topic)
    text = json.dumps(message)
    text = re.sub(r'"17981856000', f'"{int(now.timestamp())}0', text)
    text = text.replace("2026-12-25T08:00:00Z", now.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z")
    if topic == "otel.spans":
        trace = (run_id * 32)[:32]
        return trace, json.loads(text.replace(str(key), trace))
    if topic.startswith(("otel.", "k8s.")):
        key = f"smoke-{run_id}"
    message = json.loads(text)
    if topic == "features.service_window":  # its time is a whole minute, too coarse for a run
        message["minute"] = f"{now:%Y-%m-%dT%H:%M}:00Z"
        message["features"]["requests"] = 1 + int(run_id, 16)
    return str(key), message


def missing(sent: Sent, lines: Iterable[str]) -> list[str]:
    """Topics whose message did not come back with the same key and value."""
    back = []
    for line in lines:
        key, _, value = line.partition("\t")
        try:
            back.append((key, json.loads(value)))
        except ValueError:
            continue
    return [topic for topic, message in sent.items() if message not in back]


def round_trip(sent: Sent) -> list[str]:
    """Write the messages and read everything that arrived since; return the topics that failed."""
    group = f"smoke-{secrets.token_hex(4)}"
    topics = [arg for topic in sent for arg in ("--topic", topic)]
    kafka(
        "kafka-consumer-groups",
        "--group",
        group,
        "--reset-offsets",
        "--to-latest",
        "--execute",
        *topics,
    )
    try:
        for topic, (key, message) in sent.items():
            options = ["--reader-property", "parse.key=true"]
            kafka(
                "kafka-console-producer",
                "--topic",
                topic,
                *options,
                stdin=f"{key}\t{json.dumps(message)}\n",
            )
        include = "|".join(re.escape(topic) for topic in sent)
        options = ["--formatter-property", "print.key=true", "--timeout-ms", "15000"]
        limit = ["--max-messages", "5000"]  # the collector may be writing at the same time
        output = kafka(
            "kafka-console-consumer", "--group", group, "--include", include, *options, *limit
        )
        return missing(sent, output.splitlines())
    finally:
        kafka("kafka-consumer-groups", "--group", group, "--delete")


def main() -> int:
    """Check the cluster, send one message per topic and report."""
    context = run(["kubectl", "config", "current-context"]).strip()
    if context != CONTEXT:
        print(f"the current context is {context!r}, not {CONTEXT!r}", file=sys.stderr)
        return 2
    now, run_id = datetime.now(UTC), secrets.token_hex(4)
    sent = {topic: fresh(topic, now, run_id) for topic in registry() if "*" not in topic}
    for topic, (key, message) in sent.items():
        if found := problems(topic, key, message):
            print(f"{topic}: not sent, breaks its contract: {found[0]}", file=sys.stderr)
            return 1
    lost = round_trip(sent)
    for topic in sent:
        print(f"{'LOST' if topic in lost else 'ok  '} {topic}")
    return 1 if lost else 0


if __name__ == "__main__":
    sys.exit(main())
