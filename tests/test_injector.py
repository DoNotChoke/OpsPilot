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
    """Records calls instead of running kubectl; can fail on chosen steps."""

    def __init__(self, fail: tuple[str, ...] = ()) -> None:
        self.calls: list[str] = []
        self.fail = fail

    def _step(self, name: str) -> None:
        """Record a call and fail if asked to."""
        self.calls.append(name)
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
        lambda d: d.update(fault_type="slow"),
        lambda d: d.update(expected_action_kinds=["delete"]),
        lambda d: d.update(expected_action_kinds=[]),
        lambda d: d.update(id="S02"),
        lambda d: d.pop("target_service"),
    ],
)
def test_invalid_or_unsafe_scenario_is_rejected(tmp_path: Path, change: Any) -> None:
    """Faults only ever select pods in namespace shop, and labels stay inside the contract."""
    with pytest.raises(InjectorError):
        injector.load_scenario("S01", broken(tmp_path, change))


def test_manifest_lives_outside_the_shop_and_hides_the_scenario(s01: Scenario) -> None:
    """Chaos objects are in chaos-mesh, end by themselves, and do not name the scenario."""
    manifest = injector.chaos_manifest(s01, "inj-0007", 90)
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
            store.begin(scenario, 60)
        raise KeyboardInterrupt

    monkeypatch.setattr(injector, "_kubectl", lambda *args, **kwargs: injector.CONTEXT)
    monkeypatch.setattr(injector, "TruthStore", lambda: store)
    monkeypatch.setattr(injector, "inject", interrupted)
    assert injector.main(["inject", "S01"]) == 130
    assert message in capsys.readouterr().err
