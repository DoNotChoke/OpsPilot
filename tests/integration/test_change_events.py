"""What change-publisher writes to change.events while the shop changes (P2-02)."""

import json
import subprocess
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from scripts.kafka_smoke import kafka
from scripts.topics import problems
from target.injector import (
    FAULT_TYPES,
    KindCluster,
    TruthStore,
    inject,
    load_scenario,
    with_variant,
)
from tests.integration.support import KUBECTL, kubectl_json

pytestmark = pytest.mark.integration

TOPIC = "change.events"
FLAG = "imageSlowLoad"  # has no effect without a real browser


def kubectl(*args: str) -> None:
    """Change the shop like a person."""
    subprocess.run([*KUBECTL, "-n", "shop", *args], check=True, capture_output=True)


def set_flag(variant: str) -> None:
    """Set the harmless flag."""
    config = kubectl_json("shop", "get", "configmap", "flagd-config")["data"]["demo.flagd.json"]
    data = {"data": {"demo.flagd.json": with_variant(config, FLAG, variant)}}
    kubectl("patch", "configmap", "flagd-config", "--type=merge", "-p", json.dumps(data))


@pytest.fixture
def new_lines() -> Callable[[], list[str]]:
    """Reads everything written since the test began: headers, key and value."""
    if not kubectl_json("opspilot", "get", "pods", "-l", "app.kubernetes.io/name=change-publisher")[
        "items"
    ]:
        pytest.skip("change-publisher is not deployed; run make up PROFILE=data")
    if TruthStore().active.exists():
        pytest.skip("a fault is already active (make chaos-stop)")
    end = kafka("kafka-get-offsets", "--topic", TOPIC).strip().rpartition(":")[2]

    def read() -> list[str]:
        """Read until nothing comes for two seconds."""
        shown = ("--formatter-property", "print.key=true")
        more = ("--formatter-property", "print.headers=true")
        where = ("--topic", TOPIC, "--partition", "0", "--offset", end, "--timeout-ms", "2000")
        return kafka("kafka-console-consumer", *where, *shown, *more).splitlines()

    return read


def test_every_kind_of_change_arrives_in_time(new_lines: Callable[[], list[str]]) -> None:
    """Made with kubectl, so by nobody the publisher could know about."""
    wanted = {
        ("flag", FLAG),
        ("scale", "image-provider"),
        ("config", "image-provider"),
        ("deploy", "email"),
    }
    try:
        set_flag("5sec")
        kubectl("scale", "deployment/image-provider", "--replicas=2")
        kubectl("set", "env", "deployment/image-provider", "PUBLISHER_TEST=1")
        kubectl("rollout", "restart", "deployment/email")
        changed = time.monotonic()
        events = []
        while time.monotonic() - changed < 30:
            events = [json.loads(line.split("\t")[2]) for line in new_lines()]
            if wanted <= {(event["kind"], event["target"]) for event in events}:
                break
        else:
            pytest.fail(f"not all within 30 s: {events}")
        print(f"all four after at most {time.monotonic() - changed:.0f} s")
    finally:
        set_flag("off")
        kubectl("scale", "deployment/image-provider", "--replicas=1")
        kubectl("set", "env", "deployment/image-provider", "PUBLISHER_TEST-")


def test_injected_faults_look_like_any_change(
    new_lines: Callable[[], list[str]], tmp_path: Path
) -> None:
    """S05 and S06 are seen, start and end, but nothing says that they were injected."""
    scenarios = [load_scenario("S05"), load_scenario("S06")]
    stores = [TruthStore(tmp_path / scenario.id) for scenario in scenarios]
    with ThreadPoolExecutor(2) as pool:
        runs = [
            pool.submit(inject, scenario, 10, KindCluster(), store)
            for scenario, store in zip(scenarios, stores, strict=True)
        ]
    for run in runs:
        run.result()
    truth = [json.loads(store.records.read_text()) for store in stores]
    time.sleep(12)  # the end of the later one has to arrive too
    lines = new_lines()
    messages = [line.split("\t") for line in lines]
    events = [json.loads(value) for _, _, value in messages]
    keys = [key for _, key, _ in messages]
    broken = [problems(TOPIC, key, event) for key, event in zip(keys, events, strict=True)]
    assert not any(broken), broken
    assert {headers for headers, _, _ in messages} == {"NO_HEADERS"}
    flag = [e["detail"] for e in events if e["target"] == "paymentFailure"]
    images = [e["detail"] for e in events if (e["kind"], e["target"]) == ("deploy", "currency")]
    assert flag == ["off -> 50%", "50% -> off"]
    assert len(images) == 2 and images[0].endswith("hotfix1") and "hotfix1 -> " in images[1]
    secret = {record[key] for record in truth for key in ("scenario_id", "injection_id")}
    secret |= FAULT_TYPES | {"chaos", "inject", "inj-", "scenario"}
    text = "\n".join(lines).lower()
    assert [word for word in secret if word.lower() in text] == []
