"""`change_cep` and `log_templates` in a small Flink inside their image, on made-up streams (P2-07).

They need Docker and the image, but no cluster. Time goes on with the messages, so half an hour of
the shop takes a few seconds.
"""

import ast
import json
import subprocess
from pathlib import Path

import pytest

from scripts.build import image_of
from tests.streams import MINUTE, NOON, Came, change, log, pods, request

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = Path(__file__).with_name("made_up.py")


def run(job: str, view: str, stream: list[Came]) -> dict[str, list[list[str]]]:
    """What the job finds in these messages, by view."""
    if subprocess.run(
        ["docker", "image", "inspect", image_of("flink")], capture_output=True
    ).returncode:
        pytest.skip("no image: make build SVC=flink")
    end = max(came for *_, came in stream) + 5 * MINUTE
    tick = log("end", end, "tick") if job == "log_templates" else request("end", end)
    lines = [*sorted(stream, key=lambda each: each[2]), tick]
    command = ["docker", "run", "--rm", "-i", "-v", f"{SCRIPT}:/tmp/made_up.py:ro"]
    command += [
        "-v",
        f"{ROOT}/streaming:/app/streaming:ro",
        "--entrypoint",
        "python",
        image_of("flink"),
        "/tmp/made_up.py",
        job,
        view,
    ]
    text = "\n".join(json.dumps(line) for line in lines)
    done = subprocess.run(command, input=text, capture_output=True, text=True, timeout=300)
    assert done.returncode == 0, done.stderr[-3000:]
    found: dict[str, list[list[str]]] = {view: [], "refused": []}
    for line in done.stdout.splitlines():
        if "FOUND " in line:
            name, _, row = line.partition("FOUND ")[2].partition(" ")
            found[name].append(ast.literal_eval(row))
    return found


def failing(service: str, minute: int) -> list[Came]:
    """Enough failed requests for trouble."""
    return [request(service, NOON + minute * MINUTE + n, n, failed=True) for n in range(3)]


def test_a_change_with_trouble_soon_after_it_is_found() -> None:
    """Each service is one story; `change` and `trouble` are minutes after noon."""
    stream: list[Came] = []
    for minute in range(26):
        at = NOON + minute * MINUTE
        for service in ("quiet", "broken", "slowly", "twice", "asked", "alone", "stuck", "before"):
            stream += [request(service, at + 100 + n, n) for n in range(3)]
        # As in S05: the new pod cannot start, the old one goes on, and no request fails.
        stream.append(pods("stuck", at + 500, desired=1, available=0 if 4 <= minute <= 9 else 1))
        if minute >= 1:
            stream += failing("before", minute)
    for service in ("quiet", "broken", "slowly", "twice", "asked", "stuck", "before"):
        stream.append(change(service, NOON + 2 * MINUTE + 30_000))
    stream.append(change("twice", NOON + 5 * MINUTE + 30_000))
    stream.append(change("alone", NOON + 5 * MINUTE, kind="flag"))
    stream += failing("broken", 4) + failing("alone", 7) + failing("slowly", 15)
    stream += failing("twice", 8) + failing("broken", 20)
    stream += [
        request("frontend", NOON + 6 * MINUTE + n, n, failed=True, asks="asked") for n in range(3)
    ]
    found = run("change_cep", "changes", [*stream, ("otel.metrics", "{", NOON)])
    changes = [
        (service, (int(changed) - NOON) / 1000, (int(at) - NOON) / MINUTE)
        for service, changed, _, at, trouble, _ in found["changes"]
        if trouble == "True"
    ]
    minutes = {(row[0], int(row[5]) // MINUTE - NOON // MINUTE) for row in found["changes"]}
    assert {("broken", 2), ("broken", 4)} <= minutes  # trouble at 5 is known from minute 4
    first, second = 2 * 60 + 33, 5 * 60 + 33
    assert sorted(changes) == [
        ("asked", first, 7),
        ("broken", first, 5),
        ("stuck", first, 6),  # when the pod is missing for the second minute
        ("twice", second, 9),
    ]
    alone = [(row[0], row[2]) for row in found["changes"] if row[4] == "False"]
    assert sorted({service for service, _ in alone}) == [
        *("asked", "before", "broken", "quiet", "slowly", "stuck", "twice"),
    ]
    assert len(alone) == 8 and {detail for _, detail in alone} == {"deploy: image 1 -> 2"}
    assert [(row[0], row[3][:8]) for row in found["refused"]] == [("otel.metrics", "not JSON")]


def test_a_template_is_new_once_and_not_on_the_first_day() -> None:
    """Copies in the same minute count once, late logs never."""
    day = NOON + 24 * 60 * MINUTE
    stream = [
        log("cart", NOON + 1000, "order 1 placed"),
        log("cart", NOON + 2000, "order 2 placed"),
    ]
    stream += [
        log("cart", day + MINUTE, "order 3 placed"),
        log("cart", day + MINUTE + 1, "is full"),
    ]
    stream += [stream[-1], log("cart", day + 2 * MINUTE, "is full")]
    stream += [log("cart", day, "too late", late=3 * MINUTE)]
    found = run("log_templates", "counted", stream)
    rows = [
        (int(row[1]) - NOON, int(row[3]), row[5], row[6])
        for row in sorted(found["counted"], key=lambda row: (row[1], row[5]))
        if row[0] == "cart"
    ]
    assert rows == [
        (0, 2, "order 1 placed", "None"),
        (day - NOON + MINUTE, 1, "None", "0"),
        (day - NOON + MINUTE, 1, "is full", "1"),
        (day - NOON + 2 * MINUTE, 1, "None", "0"),
    ]
