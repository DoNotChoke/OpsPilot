"""observability/rules/shop.yaml, run by promtool against made-up metrics of the shop."""

import json
import re
import subprocess
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
RULES = yaml.safe_load((ROOT / "observability/rules/shop.yaml").read_text())
ALERTS = {
    rule["alert"]: rule
    for group in RULES["spec"]["groups"]
    for rule in group["rules"]
    if "alert" in rule
}
STEP = 30  # seconds between samples and between evaluations, as in the cluster
START = 90 * 60  # the fault begins after 90 quiet minutes
END = START + 12 * 60
MIB = 2**20
Curve = Callable[[int], float]  # value at a second


def after(normal: float, fault: float, start: int = START, end: int = END + 1) -> Curve:
    """One value, and another one between two moments."""
    return lambda t: fault if start <= t < end else normal


class Shop:
    """Metrics of `payment` and what the rules need around it; tests change what a fault does."""

    def __init__(self) -> None:
        """A healthy shop: a payment every four seconds, in 4 ms."""
        self.rate: Curve = lambda _: 0.25
        self.errors: Curve = lambda _: 0
        self.seconds: Curve = lambda _: 0.004
        self.server = "payment"
        self.forgotten = END + STEP  # when Tempo drops the series of the requests
        self.gauges: dict[str, Curve] = {}
        shop = 'namespace="shop",container="payment"'
        tools = 'namespace="observability",container="tempo"'
        self.gauge(f"kube_pod_container_info{{{shop}}}", lambda _: 1)
        self.gauge(f'kube_pod_container_resource_limits{{{shop},resource="cpu"}}', lambda _: 1)
        memory = f'kube_pod_container_resource_limits{{{shop},resource="memory"}}'
        self.gauge(memory, lambda _: 100 * MIB)
        self.gauge(f"kube_pod_container_status_restarts_total{{{shop}}}", lambda _: 2)
        self.gauge(f"container_memory_working_set_bytes{{{shop}}}", lambda _: 60 * MIB)
        self.gauge(f"container_cpu_usage_seconds_total{{{shop}}}", lambda t: 0.01 * t)
        self.gauge(
            'kube_deployment_status_replicas_unavailable{namespace="shop",deployment="payment"}',
            lambda _: 0,
        )
        self.gauge(f"kube_pod_container_status_ready{{{tools}}}", lambda _: 1)
        self.gauge(f"container_start_time_seconds{{{tools}}}", lambda _: 0)

    def gauge(self, series: str, curve: Curve) -> None:
        """Set a series; the part before the brace is enough for one that exists."""
        known = [name for name in self.gauges if name.startswith(series)]
        self.gauges[known[0] if known else series] = curve

    def series(self) -> list[dict[str, str]]:
        """All series in the notation of promtool."""
        graph = "traces_service_graph_request"
        labels = f'client="checkout",server="{self.server}"'
        slow = [0.005, 0.2, 0.8, 1.6]
        counters: dict[str, Curve] = {
            f"{graph}_total{{{labels}}}": self.rate,
            f"{graph}_failed_total{{{labels}}}": self.errors,
            f'{graph}_client_seconds_bucket{{{labels},le="+Inf"}}': self.rate,
        }
        for bound in slow:

            def below(t: int, bound: float = bound) -> float:
                """Requests per second that are faster than the bound."""
                return self.rate(t) if self.seconds(t) <= bound else 0

            counters[f'{graph}_client_seconds_bucket{{{labels},le="{bound}"}}'] = below
        moments = range(0, END + STEP, STEP)
        found = {name: [f"{curve(t):g}" for t in moments] for name, curve in self.gauges.items()}
        for name, curve in counters.items():
            total, values = 0.0, list[str]()
            for t in moments:
                total += curve(t) * STEP
                values.append(f"{total:g}" if t < self.forgotten else "stale")
            found[name] = values
        return [{"series": name, "values": " ".join(values)} for name, values in found.items()]


def at(minutes: float) -> int:
    """A moment after the fault began."""
    return START + int(minutes * 60)


@pytest.fixture
def expect(tmp_path: Path) -> Callable[[Shop, Mapping[float, set[str]]], None]:
    """Compare the firing alerts, minutes after the fault began, with exactly these names."""

    def check(shop: Shop, expected: Mapping[float, set[str]]) -> None:
        """Let promtool evaluate the rules."""
        tests = [
            {
                "expr": 'ALERTS{alertstate="firing"}',
                "eval_time": f"{at(minutes)}s",
                "exp_samples": [
                    {"labels": f"ALERTS{{{labels(name)}}}", "value": 1} for name in sorted(names)
                ],
            }
            for minutes, names in expected.items()
        ]
        test = {
            "rule_files": ["rules.yaml"],
            "evaluation_interval": f"{STEP}s",
            "group_eval_order": [group["name"] for group in RULES["spec"]["groups"]],
            "tests": [
                {
                    "interval": f"{STEP}s",
                    "input_series": shop.series(),
                    "promql_expr_test": tests,
                }
            ],
        }
        (tmp_path / "rules.yaml").write_text(yaml.safe_dump(RULES["spec"]))
        (tmp_path / "test.yaml").write_text(json.dumps(test))
        command = ["promtool", "test", "rules", "test.yaml"]
        result = subprocess.run(command, cwd=tmp_path, capture_output=True, text=True)
        assert result.returncode == 0, result.stdout + result.stderr

    return check


def labels(name: str) -> str:
    """All labels of a firing alert about payment."""
    wanted = ALERTS[name]["labels"] | {
        "alertname": name,
        "alertstate": "firing",
        "service": "payment",
    }
    return ",".join(f'{key}="{value}"' for key, value in wanted.items())


def test_a_healthy_shop_is_quiet(expect: Any) -> None:
    """From the first minute, when nothing is usual yet, to the end."""
    minutes = [t / 60 - START / 60 for t in range(0, END, 300)]
    expect(Shop(), {minute: set() for minute in minutes})


def test_failing_requests(expect: Any) -> None:
    """Half of the payments fail; the alert ends soon after the fault."""
    shop = Shop()
    shop.errors = after(0, 0.125, end=at(5))
    expect(shop, {0: set(), 3: {"ShopRequestErrors"}, 5: {"ShopRequestErrors"}, 8: set()})


def test_a_few_failing_requests_are_normal(expect: Any) -> None:
    """Three of a hundred."""
    shop = Shop()
    shop.errors = after(0, 0.0075)
    expect(shop, {3: set(), 10: set()})


def test_a_slow_network_shows_at_the_caller(expect: Any) -> None:
    """800 ms more. The only series with that delay is the client's."""
    shop = Shop()
    shop.seconds = after(0.004, 0.804)
    expect(shop, {0: set(), 3: {"ShopRequestsSlow"}, 10: {"ShopRequestsSlow"}})


def test_a_service_that_is_always_slow_is_not_an_alert(expect: Any) -> None:
    """Compared with what is usual for it."""
    shop = Shop()
    shop.seconds = lambda _: 0.5
    expect(shop, {0: set(), 10: set()})
    shop.seconds = after(0.004, 0.1)  # much more than usual, but nobody notices
    expect(shop, {3: set()})


def test_missing_requests(expect: Any) -> None:
    """Orders hang: no error, no latency, the requests just stop to appear."""
    shop = Shop()
    shop.rate = after(0.25, 0)
    missing: dict[float, set[str]] = {
        0: set(),
        3: {"ShopRequestsMissing"},
        10: {"ShopRequestsMissing"},
    }
    expect(shop, missing)
    shop.forgotten = at(4)
    expect(shop, missing)


def test_a_quieter_minute_is_normal(expect: Any) -> None:
    """Customers come and go."""
    shop = Shop()
    shop.rate = after(0.25, 0.125)
    expect(shop, {3: set(), 10: set()})


@pytest.mark.parametrize("change", ["restarted", "not ready"])
def test_missing_telemetry_is_not_missing_traffic(change: str, expect: Any) -> None:
    """Without Tempo, every service seems to have no traffic."""
    shop = Shop()
    shop.rate = after(0.25, 0, end=at(3))
    if change == "restarted":
        shop.gauge("container_start_time_seconds", after(0, START))
    else:
        shop.gauge("kube_pod_container_status_ready", after(1, 0, end=at(1)))
    expect(shop, {2: set(), 3: set(), 4: set(), 8: set()})


@pytest.mark.parametrize("server", ["flagd", "gateway"])
def test_other_servers_do_not_count(server: str, expect: Any) -> None:
    """Streams to flagd end with errors, and the gateway is not part of the shop."""
    shop = Shop()
    shop.server = server
    if server == "flagd":
        info = 'kube_pod_container_info{namespace="shop",container="flagd"}'
        shop.gauge(info, lambda _: 1)
    shop.errors, shop.seconds = after(0, 0.25), after(0.004, 0.8)
    expect(shop, {3: set(), 10: set()})
    shop.rate = after(0.25, 0)
    expect(shop, {3: set(), 10: set()})


def test_a_version_that_cannot_start(expect: Any) -> None:
    """The old pod still serves, so this is the only symptom."""
    shop = Shop()
    shop.gauge("kube_deployment_status_replicas_unavailable", after(0, 1))
    expect(shop, {0.5: set(), 2: {"ShopPodsUnavailable"}, 10: {"ShopPodsUnavailable"}})


def test_a_normal_rollout_is_quiet(expect: Any) -> None:
    """New pods need some seconds."""
    shop = Shop()
    shop.gauge("kube_deployment_status_replicas_unavailable", after(0, 1, end=at(0.9)))
    expect(shop, {0.5: set(), 1: set(), 2: set()})


def test_a_restart(expect: Any) -> None:
    """One is enough, and it is forgotten after three minutes."""
    shop = Shop()
    shop.gauge("kube_pod_container_status_restarts_total", after(2, 3))
    expect(shop, {-1: set(), 1: {"ShopContainerRestarted"}, 5: set()})


def test_a_busy_cpu(expect: Any) -> None:
    """At its limit for more than a minute, not for a moment."""
    shop = Shop()

    def used(end: int) -> Curve:
        """Seconds of CPU used, one per second during the fault."""
        return lambda t: 0.01 * t + max(0, min(t, end) - START)

    shop.gauge("container_cpu_usage_seconds_total", used(END))
    expect(shop, {0: set(), 3: {"ShopCpuSaturated"}})
    shop.gauge("container_cpu_usage_seconds_total", used(at(1)))  # a start of a JVM
    expect(shop, {1: set(), 1.5: set(), 2: set(), 3: set()})


def test_a_memory_leak(expect: Any) -> None:
    """Seen as growth before the limit is reached, and at the limit in any case."""
    shop = Shop()
    shop.gauge("container_memory_working_set_bytes", after(30 * MIB, 75 * MIB))
    expect(shop, {0: set(), 3: {"ShopMemorySaturated"}})
    shop.gauge("container_memory_working_set_bytes", after(88 * MIB, 97 * MIB))
    expect(shop, {0: set(), 3: {"ShopMemorySaturated"}})
    shop.gauge("container_memory_working_set_bytes", after(75 * MIB, 90 * MIB))
    expect(shop, {3: set()})


def test_a_leak_that_ends_in_a_restart_within_a_minute(expect: Any) -> None:
    """A JVM hides a leak in its heap; the container then fills up in one minute (S07)."""
    shop = Shop()
    shop.gauge("container_memory_working_set_bytes", after(36 * MIB, 85 * MIB, end=at(1)))
    expect(shop, {0: set(), 0.5: {"ShopMemorySaturated"}, 1: set()})


def test_alerts_say_which_service_and_nothing_about_the_test() -> None:
    """The commander reads them. A name of a scenario or of the tool would be the answer."""
    for name, rule in ALERTS.items():
        assert set(rule["labels"]) == {"signal", "severity", "namespace"}, name
        assert "{{ $labels.service }}" in rule["annotations"]["summary"], name
        text = json.dumps([name, rule["labels"], rule["annotations"]])
        assert not re.search(r"\bS\d\d\b|chaos|inject|scenario|flagd|fault", text, re.IGNORECASE)
    signals = [rule["labels"]["signal"] for rule in ALERTS.values()]
    assert len(signals) == len(set(signals))
