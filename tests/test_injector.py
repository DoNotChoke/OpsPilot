"""Unit tests for target/injector.py; tests/integration/test_chaos.py covers the real fault."""

import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

from target import injector
from target.injector import SCENARIOS, InjectorError, Scenario, TruthStore

ROOT = Path(__file__).resolve().parents[1]
START = datetime(2026, 12, 22, 8, 0, tzinfo=UTC)
SCENARIO_IDS = sorted(p.stem for p in SCENARIOS.glob("*.yaml"))


class FakeCluster:
    """A shop in memory instead of kubectl; can fail on chosen steps."""

    def __init__(self, fail: tuple[str, ...] = ()) -> None:
        self.calls: list[str] = []
        self.written: list[Any] = []
        self.fail = fail
        self.flags = {"paymentFailure": "off", "recommendationCacheFailure": "off"}
        self.images = {"currency": "demo:3.2.0-currency"}

    def _step(self, name: str, *written: Any) -> None:
        """Record a call and what it sends to the cluster, and fail if asked to."""
        self.calls.append(name)
        self.written.extend(written)
        if name in self.fail:
            raise InjectorError(f"{name} failed")

    def apply(self, manifest: dict[str, Any]) -> None:
        """Pretend to create the chaos object."""
        self._step("apply")

    def wait_injected(self, kind: str, name: str) -> None:
        """Pretend to wait for the fault."""
        self._step("wait")

    def delete(self, kind: str, name: str) -> None:
        """Pretend to remove the chaos object."""
        self._step("delete")

    def get_flag(self, name: str) -> str:
        """Current variant of a flag."""
        return self.flags[name]

    def set_flag(self, name: str, variant: str) -> None:
        """Change a flag."""
        self._step(f"flag {variant}", name, variant)
        self.flags[name] = variant

    def get_image(self, deployment: str) -> str:
        """Current image of a deployment."""
        return self.images[deployment]

    def set_image(self, deployment: str, image: str) -> None:
        """Change an image."""
        self._step(f"image {image}", deployment, image)
        self.images[deployment] = image

    def wait_image_error(self, deployment: str) -> None:
        """Pretend that the new pod cannot start."""
        self._step("wait image error")

    def wait_rollout(self, deployment: str) -> None:
        """Pretend that all pods are ready."""
        self._step("wait rollout")

    def restart(self, deployment: str) -> None:
        """Pretend to replace the pods."""
        self._step("restart")


class Clock:
    """Time that only moves when someone sleeps."""

    def __init__(self) -> None:
        self.now = START
        self.interrupt_after: float | None = None

    def __call__(self) -> datetime:
        """Current fake time."""
        return self.now

    def sleep(self, seconds: float) -> None:
        """Advance time, or raise Ctrl-C part of the way through."""
        if self.interrupt_after is not None:
            self.now += timedelta(seconds=self.interrupt_after)
            raise KeyboardInterrupt
        self.now += timedelta(seconds=seconds)


@pytest.fixture
def store(tmp_path: Path) -> TruthStore:
    """An empty truth store."""
    return TruthStore(tmp_path / "truth")


@pytest.fixture
def s01() -> Scenario:
    """The real S01 scenario."""
    return injector.load_scenario("S01")


def truth(store: TruthStore) -> list[dict[str, Any]]:
    """All truth records written so far."""
    if not store.records.exists():
        return []
    return [json.loads(line) for line in store.records.read_text().splitlines()]


def test_s01_matches_the_project_scenario_table(s01: Scenario) -> None:
    """S01 is an 800 ms delay on payment (PROJECT §8.1), and params agree with the manifest."""
    assert (s01.target_service, s01.fault_type) == ("payment", "latency")
    assert s01.expected_action_kinds == ["none", "escalate"]
    assert s01.params == {"delay_ms": 800}
    assert s01.chaos is not None
    assert s01.chaos["spec"]["delay"]["latency"] == "800ms"


@pytest.mark.parametrize("scenario_id", SCENARIO_IDS)
def test_every_scenario_file_is_valid(scenario_id: str) -> None:
    """Scenario files load, which checks ids, enums and the shop-only selectors."""
    assert injector.load_scenario(scenario_id).id == scenario_id


def test_unknown_scenario_lists_the_available_ones() -> None:
    """A typo gets a useful message."""
    with pytest.raises(InjectorError, match=r"S99.*S01"):
        injector.load_scenario("S99")


def broken(tmp_path: Path, change: Any) -> Path:
    """Copy S01 with a change applied, and return the directory."""
    data = yaml.safe_load((SCENARIOS / "S01.yaml").read_text())
    change(data)
    (tmp_path / "S01.yaml").write_text(yaml.safe_dump(data))
    return tmp_path


@pytest.mark.parametrize(
    "change",
    [
        lambda d: d["chaos"]["spec"]["selector"].update(namespaces=["kube-system"]),
        lambda d: d["chaos"]["spec"]["selector"].update(namespaces=["shop", "argocd"]),
        lambda d: d["chaos"]["spec"]["selector"].pop("namespaces"),
        lambda d: d["chaos"]["spec"].update(target={"mode": "all", "selector": {}}),
        lambda d: d["chaos"]["spec"].update(target={"mode": "all"}),
        lambda d: d["chaos"].update(metadata={"namespace": "shop"}),
        lambda d: d["chaos"].update(kind="Schedule"),
        lambda d: d["chaos"].update(repeat="often"),
        lambda d: d.update(fault_type="slow"),
        lambda d: d.update(expected_action_kinds=["delete"]),
        lambda d: d.update(expected_action_kinds=[]),
        lambda d: d.update(id="S02"),
        lambda d: d.pop("target_service"),
        lambda d: d.pop("chaos"),
        lambda d: d.update(flag={"name": "paymentFailure", "variant": "50%"}),
        lambda d: (d.pop("chaos"), d.update(flag={"name": "paymentFailure"})),
        lambda d: (d.pop("chaos"), d.update(image={"deployment": "x", "namespace": "argocd"})),
    ],
)
def test_invalid_or_unsafe_scenario_is_rejected(tmp_path: Path, change: Any) -> None:
    """Faults only ever select pods in namespace shop, and labels stay inside the contract."""
    with pytest.raises(InjectorError):
        injector.load_scenario("S01", broken(tmp_path, change))


def test_manifest_lives_outside_the_shop_and_hides_the_scenario(s01: Scenario) -> None:
    """Chaos objects are in chaos-mesh, end by themselves, and do not name the scenario."""
    manifest = injector.chaos_manifest(s01.chaos or {}, "inj-0007", 90)
    assert manifest["metadata"] == {"name": "inj-0007", "namespace": "chaos-mesh"}
    assert manifest["spec"]["duration"] == "90s"
    assert "S01" not in json.dumps(manifest)


@pytest.mark.parametrize(("text", "seconds"), [("90s", 90), ("10m", 600), ("1h", 3600)])
def test_duration_is_parsed(text: str, seconds: int) -> None:
    """Durations use the units Chaos Mesh and kubectl use."""
    assert injector.parse_duration(text) == seconds


@pytest.mark.parametrize("text", ["", "10", "0s", "-5m", "1d", "5m30s"])
def test_bad_duration_is_rejected(text: str) -> None:
    """Anything ambiguous is refused instead of guessed."""
    with pytest.raises(InjectorError):
        injector.parse_duration(text)


def test_full_injection_writes_one_truth_line(s01: Scenario, store: TruthStore) -> None:
    """The record has exactly the fields of PROJECT §7.2 and the real start and end."""
    clock, cluster = Clock(), FakeCluster()
    injector.inject(s01, 600, cluster, store, now=clock, sleep=clock.sleep)
    assert cluster.calls == ["apply", "wait", "delete"]
    [record] = truth(store)
    section = (ROOT / "PROJECT.md").read_text().split("### 7.2", 1)[1]
    example = re.search(r"```json\n(.*?)```", section, flags=re.DOTALL)
    assert example is not None
    assert list(record) == list(json.loads(example.group(1)))
    assert record["injection_id"] == "inj-0001"
    assert record["t_start"] == "2026-12-22T08:00:00Z"
    assert record["t_end"] == "2026-12-22T08:10:00Z"
    assert not store.active.exists()


def test_ids_increase(s01: Scenario, store: TruthStore) -> None:
    """Each injection gets the next id."""
    clock = Clock()
    for _ in range(2):
        injector.inject(s01, 60, FakeCluster(), store, now=clock, sleep=clock.sleep)
    assert [r["injection_id"] for r in truth(store)] == ["inj-0001", "inj-0002"]


def test_ctrl_c_removes_the_fault_and_closes_the_record(s01: Scenario, store: TruthStore) -> None:
    """An interrupted run still cleans up and records the real end time."""
    clock, cluster = Clock(), FakeCluster()
    clock.interrupt_after = 30
    with pytest.raises(KeyboardInterrupt):
        injector.inject(s01, 600, cluster, store, now=clock, sleep=clock.sleep)
    assert cluster.calls[-1] == "delete"
    assert [r["t_end"] for r in truth(store)] == ["2026-12-22T08:00:30Z"]


@pytest.mark.parametrize("step", ["apply", "wait"])
def test_failed_injection_leaves_no_truth(s01: Scenario, store: TruthStore, step: str) -> None:
    """If the fault never took effect it is removed and not scored."""
    clock, cluster = Clock(), FakeCluster(fail=(step,))
    with pytest.raises(InjectorError, match=step):
        injector.inject(s01, 600, cluster, store, now=clock, sleep=clock.sleep)
    assert cluster.calls[-1] == "delete"
    assert truth(store) == []
    assert not store.active.exists()


def test_second_injection_is_refused(s01: Scenario, store: TruthStore) -> None:
    """Two faults at once would make the truth ambiguous."""
    clock = Clock()
    with pytest.raises(InjectorError):
        injector.inject(s01, 60, FakeCluster(fail=("delete",)), store, clock, clock.sleep)
    cluster = FakeCluster()
    with pytest.raises(InjectorError, match="inj-0001"):
        injector.inject(s01, 60, cluster, store, now=clock, sleep=clock.sleep)
    assert cluster.calls == []


def test_stop_finishes_what_a_dead_injector_left(s01: Scenario, store: TruthStore) -> None:
    """`stop` removes the fault; the end is capped where Chaos Mesh ended it by itself."""
    clock = Clock()
    with pytest.raises(InjectorError):
        injector.inject(s01, 60, FakeCluster(fail=("delete",)), store, clock, clock.sleep)
    assert truth(store) == []
    clock.now += timedelta(hours=1)
    cluster = FakeCluster()
    record = injector.stop(cluster, store, now=clock)
    assert cluster.calls == ["delete"]
    assert truth(store) == [record]
    assert record is not None
    assert record["t_end"] == "2026-12-22T08:01:00Z"


def test_stop_without_an_active_injection_does_nothing(store: TruthStore) -> None:
    """`stop` is safe to run at any time."""
    cluster = FakeCluster()
    assert injector.stop(cluster, store) is None
    assert cluster.calls == []


def test_wrong_kube_context_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """Faults are only ever injected into kind-opspilot."""
    monkeypatch.setattr(injector, "_kubectl", lambda *args, **kwargs: "prod-cluster\n")
    assert injector.main(["inject", "S01", "--duration", "1m"]) == 1


@pytest.mark.parametrize(("cleaned", "message"), [(True, "was removed"), (False, "chaos-stop")])
def test_ctrl_c_message_tells_whether_the_fault_is_gone(
    store: TruthStore,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    cleaned: bool,
    message: str,
) -> None:
    """A second Ctrl-C during cleanup must not claim that the shop is healthy."""

    def interrupted(scenario: Scenario, *args: Any) -> None:
        """Ctrl-C, with or without a finished cleanup."""
        if not cleaned:
            store.begin(scenario, 60, {})
        raise KeyboardInterrupt

    monkeypatch.setattr(injector, "_kubectl", lambda *args, **kwargs: injector.CONTEXT)
    monkeypatch.setattr(injector, "TruthStore", lambda: store)
    monkeypatch.setattr(injector, "inject", interrupted)
    assert injector.main(["inject", "S01"]) == 130
    assert message in capsys.readouterr().err


SCENARIO_TABLE = {
    "S01": ("payment", "latency", ["none", "escalate"]),
    "S02": ("product-catalog", "crashloop", ["restart", "none"]),
    "S03": ("checkout", "oom", ["scale", "rollback"]),
    "S04": ("recommendation", "cpu_saturation", ["scale"]),
    "S05": ("currency", "bad_deploy", ["rollback"]),
    "S06": ("payment", "error_rate", ["toggle_flag"]),
    "S07": ("recommendation", "cache_failure", ["toggle_flag"]),
    "S08": ("ad", "cpu_saturation", ["toggle_flag"]),
    "S09": ("payment", "dependency_down", ["none", "escalate"]),
    "S10": ("shipping", "dns_failure", ["none", "escalate"]),
}


@pytest.mark.parametrize("scenario_id", SCENARIO_TABLE)
def test_scenarios_match_the_project_table(scenario_id: str) -> None:
    """Labels used for scoring are the ones in PROJECT §8.1."""
    s = injector.load_scenario(scenario_id)
    labels = (s.target_service, s.fault_type, s.expected_action_kinds)
    assert labels == SCENARIO_TABLE[scenario_id]


def test_flag_scenario_switches_on_and_restores(store: TruthStore) -> None:
    """S06 sets a percentage and puts the original variant back."""
    clock, cluster = Clock(), FakeCluster()
    s06 = injector.load_scenario("S06")
    injector.inject(s06, 60, cluster, store, now=clock, sleep=clock.sleep)
    assert cluster.calls == ["flag 50%", "flag off"]
    assert [r["scenario_id"] for r in truth(store)] == ["S06"]


def test_cache_scenario_restarts_the_service_to_drop_the_leak(store: TruthStore) -> None:
    """S07 leaves leaked memory behind even with the flag off."""
    clock, cluster = Clock(), FakeCluster()
    s07 = injector.load_scenario("S07")
    injector.inject(s07, 60, cluster, store, now=clock, sleep=clock.sleep)
    assert cluster.calls == ["flag on", "flag off", "restart", "wait rollout"]


def test_deploy_scenario_ships_a_bad_image_and_restores(store: TruthStore) -> None:
    """S05 deploys an image that does not exist, then puts the good one back."""
    clock, cluster = Clock(), FakeCluster()
    s05 = injector.load_scenario("S05")
    injector.inject(s05, 60, cluster, store, now=clock, sleep=clock.sleep)
    bad = s05.image["image"] if s05.image else ""
    good = "image demo:3.2.0-currency"
    assert cluster.calls == [f"image {bad}", "wait image error", good, "wait rollout"]
    assert cluster.images == {"currency": "demo:3.2.0-currency"}


@pytest.mark.parametrize("scenario_id", ["S05", "S06", "S07"])
def test_writes_to_the_shop_never_name_the_scenario(scenario_id: str, store: TruthStore) -> None:
    """Agents can read what is written into the shop, so it carries no ids or labels."""
    clock, cluster = Clock(), FakeCluster()
    scenario = injector.load_scenario(scenario_id)
    injector.inject(scenario, 60, cluster, store, now=clock, sleep=clock.sleep)
    written = json.dumps(cluster.written).lower()
    assert written != "[]"
    for secret in (scenario_id.lower(), "inj-", "chaos", "truth", "opspilot", "bad"):
        assert secret not in written


def test_fault_that_is_already_present_is_refused(store: TruthStore) -> None:
    """Without a healthy original there is nothing to restore, and the truth would be wrong."""
    clock, cluster = Clock(), FakeCluster()
    cluster.flags["paymentFailure"] = "10%"
    with pytest.raises(InjectorError, match="not healthy"):
        injector.inject(injector.load_scenario("S06"), 60, cluster, store, clock, clock.sleep)
    s05 = injector.load_scenario("S05")
    cluster.images["currency"] = s05.image["image"] if s05.image else ""
    with pytest.raises(InjectorError, match="not healthy"):
        injector.inject(s05, 60, cluster, store, clock, clock.sleep)
    assert cluster.calls == []
    assert not store.active.exists()


def test_agent_fix_during_the_fault_survives_cleanup(store: TruthStore) -> None:
    """If remediation already switched the flag off, cleanup keeps it off."""
    clock, cluster = Clock(), FakeCluster()

    def remediated(seconds: float) -> None:
        """An approved toggle_flag action during the fault."""
        cluster.flags["paymentFailure"] = "off"
        clock.sleep(seconds)

    s06 = injector.load_scenario("S06")
    injector.inject(s06, 60, cluster, store, now=clock, sleep=remediated)
    assert cluster.flags["paymentFailure"] == "off"


def test_flag_fault_of_a_dead_injector_lasts_until_stop(store: TruthStore) -> None:
    """Unlike Chaos Mesh faults, a flag stays on, so the truth ends when `stop` restores it."""
    clock, cluster = Clock(), FakeCluster(fail=("flag off",))
    with pytest.raises(InjectorError):
        injector.inject(injector.load_scenario("S06"), 60, cluster, store, clock, clock.sleep)
    clock.now += timedelta(hours=1)
    cluster.fail = ()
    record = injector.stop(cluster, store, now=clock)
    assert cluster.flags["paymentFailure"] == "off"
    assert record is not None
    assert record["t_end"] == "2026-12-22T09:01:00Z"


FLAGS = """{
  "flags": {
    "a": {
      "defaultVariant": "off",
      "variants": {
        "10%": 0.1,
        "off": 0
      }
    },
    "b": {
      "defaultVariant": "off",
      "variants": {
        "off": false,
        "on": true
      }
    }
  }
}
"""


def test_changing_a_flag_touches_nothing_else() -> None:
    """Only one word changes, so ArgoCD sees no difference after a restore."""
    changed = injector.with_variant(FLAGS, "a", "10%")
    assert changed == FLAGS.replace('"off"', '"10%"', 1)
    assert injector.with_variant(changed, "a", "off") == FLAGS


@pytest.mark.parametrize(("name", "variant"), [("a", "on"), ("c", "off")])
def test_unknown_flag_or_variant_is_rejected(name: str, variant: str) -> None:
    """flagd would ignore a wrong variant silently."""
    with pytest.raises(InjectorError):
        injector.with_variant(FLAGS, name, variant)


def test_all_ten_scenarios_exist() -> None:
    """The MVP set of PROJECT §8.1 is complete."""
    assert sorted(SCENARIO_TABLE) == SCENARIO_IDS


def test_repeated_fault_becomes_a_schedule() -> None:
    """Chaos Mesh kills a container once; a schedule does it again and again."""
    chaos = injector.load_scenario("S02").chaos
    assert chaos is not None
    manifest = injector.chaos_manifest(chaos, "inj-0007", 90)
    assert manifest["kind"] == "Schedule"
    assert manifest["metadata"] == {"name": "inj-0007", "namespace": "chaos-mesh"}
    assert manifest["spec"] == {
        "schedule": f"@every {chaos['repeat']}",
        "type": "PodChaos",
        "historyLimit": 1,
        "concurrencyPolicy": "Forbid",
        "podChaos": chaos["spec"],
    }


@pytest.mark.parametrize("scenario_id", ["S02", "S03"])
def test_crash_scenarios_end_with_a_fresh_pod(scenario_id: str, store: TruthStore) -> None:
    """Otherwise the pod would sit in CrashLoopBackOff for minutes after the fault."""
    clock, cluster = Clock(), FakeCluster()
    scenario = injector.load_scenario(scenario_id)
    injector.inject(scenario, 60, cluster, store, now=clock, sleep=clock.sleep)
    assert cluster.calls == ["apply", "wait", "delete", "restart", "wait rollout"]


def test_repeated_fault_of_a_dead_injector_lasts_until_stop(store: TruthStore) -> None:
    """A schedule has no end of its own, unlike a single Chaos Mesh fault."""
    clock, cluster = Clock(), FakeCluster(fail=("delete",))
    with pytest.raises(InjectorError):
        injector.inject(injector.load_scenario("S02"), 60, cluster, store, clock, clock.sleep)
    clock.now += timedelta(hours=1)
    record = injector.stop(FakeCluster(), store, now=clock)
    assert record is not None
    assert record["t_end"] == "2026-12-22T09:01:00Z"


def test_same_flag_scenario_twice_says_it_is_active(store: TruthStore) -> None:
    """The reason is the running injection, not an unhealthy shop."""
    clock, cluster = Clock(), FakeCluster(fail=("flag off",))
    s06 = injector.load_scenario("S06")
    with pytest.raises(InjectorError):
        injector.inject(s06, 60, cluster, store, clock, clock.sleep)
    with pytest.raises(InjectorError, match="still active"):
        injector.inject(s06, 60, cluster, store, clock, clock.sleep)


def test_services_with_flag_faults_do_not_miss_a_change() -> None:
    """After a missed change, a fault stays although its flag is off, and a right repair fails."""
    values = yaml.safe_load((ROOT / "target/values/otel-demo.yaml").read_text())["components"]
    scenarios = [injector.load_scenario(path.stem) for path in SCENARIOS.glob("S*.yaml")]
    services = {s.target_service for s in scenarios if s.flag}
    assert services == {"payment", "ad", "recommendation"}
    for service in services:
        env = {e["name"]: e["value"] for e in values[service].get("envOverrides", [])}
        assert int(env.get("FLAGD_STREAM_DEADLINE_MS", 0)) >= 3_600_000, service
