"""Inject one labelled fault into the shop and record the ground truth (PROJECT §7.2, §8.1).

Truth stays on this machine, in data/truth/. Agents must never be able to read it.
"""

import argparse
import json
import re
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

import yaml

ROOT = Path(__file__).resolve().parents[1]
SCENARIOS = ROOT / "target" / "scenarios"
TRUTH_DIR = ROOT / "data" / "truth"
CONTEXT = "kind-opspilot"
SHOP = "shop"
CHAOS_NAMESPACE = "chaos-mesh"

FAULT_TYPES = {
    "latency",
    "error_rate",
    "crashloop",
    "oom",
    "cpu_saturation",
    "bad_deploy",
    "dependency_down",
    "cache_failure",
    "kafka_lag",
    "dns_failure",
}
ACTION_KINDS = {"rollback", "scale", "restart", "toggle_flag", "none", "escalate"}
UNITS = {"s": 1, "m": 60, "h": 3600}

Now = Callable[[], datetime]
Sleep = Callable[[float], None]


class InjectorError(Exception):
    """A problem to show to the user without a traceback."""


@dataclass(frozen=True)
class Scenario:
    """One fault with the labels used to score agents."""

    id: str
    target_service: str
    fault_type: str
    expected_action_kinds: list[str]
    params: dict[str, Any]
    chaos: dict[str, Any]


class Cluster(Protocol):
    """What the injector needs from the cluster."""

    def apply(self, manifest: dict[str, Any]) -> None:
        """Create a chaos object."""

    def wait_injected(self, kind: str, name: str) -> None:
        """Return once the fault is active on every selected pod."""

    def delete(self, kind: str, name: str) -> None:
        """Remove a chaos object and wait until the fault is gone."""


def _check(scenario: Scenario) -> None:
    """Reject labels outside the contract and faults that could reach beyond the shop."""
    if scenario.fault_type not in FAULT_TYPES:
        raise InjectorError(f"{scenario.id}: unknown fault_type {scenario.fault_type!r}")
    kinds = set(scenario.expected_action_kinds)
    if not kinds or not kinds <= ACTION_KINDS:
        raise InjectorError(f"{scenario.id}: bad expected_action_kinds {sorted(kinds)}")
    if set(scenario.chaos) != {"kind", "spec"}:
        raise InjectorError(f"{scenario.id}: chaos must have exactly kind and spec")
    spec = scenario.chaos["spec"]
    selectors = [spec.get("selector")]
    if "target" in spec:
        selectors.append(spec["target"].get("selector"))
    for selector in selectors:
        if (selector or {}).get("namespaces") != [SHOP]:
            raise InjectorError(f"{scenario.id}: every selector must be limited to [{SHOP}]")


def load_scenario(scenario_id: str, directory: Path = SCENARIOS) -> Scenario:
    """Read and validate one scenario file."""
    available = sorted(p.stem for p in directory.glob("*.yaml"))
    if scenario_id not in available:
        raise InjectorError(f"unknown scenario {scenario_id!r}; available: {', '.join(available)}")
    try:
        scenario = Scenario(**yaml.safe_load((directory / f"{scenario_id}.yaml").read_text()))
    except TypeError as err:
        raise InjectorError(f"{scenario_id}: {err}") from err
    if scenario.id != scenario_id:
        raise InjectorError(f"{scenario_id}.yaml declares id {scenario.id!r}")
    _check(scenario)
    return scenario


def parse_duration(text: str) -> int:
    """Convert `90s`, `10m` or `1h` to seconds."""
    match = re.fullmatch(r"([1-9]\d*)([smh])", text)
    if match is None:
        raise InjectorError(f"bad duration {text!r}; use for example 90s, 10m or 1h")
    return int(match[1]) * UNITS[match[2]]


def chaos_manifest(scenario: Scenario, injection_id: str, seconds: int) -> dict[str, Any]:
    """Build the chaos object; Chaos Mesh ends it after `seconds` even if this process dies."""
    return {
        "apiVersion": "chaos-mesh.org/v1alpha1",
        "kind": scenario.chaos["kind"],
        "metadata": {"name": injection_id, "namespace": CHAOS_NAMESPACE},
        "spec": {**scenario.chaos["spec"], "duration": f"{seconds}s"},
    }


def _utc(moment: datetime) -> str:
    """Format a time the way truth records store it."""
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class TruthStore:
    """Finished records in a JSONL file, plus the one injection that is running."""

    def __init__(self, directory: Path = TRUTH_DIR) -> None:
        self.records = directory / "fault_injections.jsonl"
        self.active = directory / "active.json"

    def _ids(self) -> list[str]:
        """Ids of all finished injections."""
        if not self.records.exists():
            return []
        lines = self.records.read_text().splitlines()
        return [json.loads(line)["injection_id"] for line in lines]

    def begin(self, scenario: Scenario, seconds: int) -> str:
        """Reserve the next id; refuses while another injection is active."""
        last = max((int(i.removeprefix("inj-")) for i in self._ids()), default=0)
        injection_id = f"inj-{last + 1:04d}"
        record = {
            "injection_id": injection_id,
            "scenario_id": scenario.id,
            "incident_hint": None,
            "target_service": scenario.target_service,
            "fault_type": scenario.fault_type,
            "t_start": None,
            "t_end": None,
            "expected_action_kinds": scenario.expected_action_kinds,
            "params": scenario.params,
        }
        state = {"kind": scenario.chaos["kind"], "seconds": seconds, "record": record}
        self.active.parent.mkdir(parents=True, exist_ok=True)
        try:
            with self.active.open("x") as file:
                json.dump(state, file)
        except FileExistsError:
            running = self.active.read_text()
            raise InjectorError(
                f"an injection is still active: {running}\nrun `make chaos-stop` first"
            ) from None
        return injection_id

    def started(self, moment: datetime) -> None:
        """Note when the fault took effect."""
        state = json.loads(self.active.read_text())
        state["record"]["t_start"] = _utc(moment)
        self.active.write_text(json.dumps(state))

    def finish(self, moment: datetime) -> dict[str, Any] | None:
        """Move the active injection to the records; drops it if the fault never took effect."""
        state = json.loads(self.active.read_text())
        record: dict[str, Any] = state["record"]
        started = record["t_start"]
        if started is not None:
            limit = datetime.fromisoformat(started) + timedelta(seconds=state["seconds"])
            record["t_end"] = _utc(min(moment, limit))
            if record["injection_id"] not in self._ids():
                with self.records.open("a") as file:
                    file.write(json.dumps(record) + "\n")
        self.active.unlink()
        return record if started is not None else None


def _now() -> datetime:
    """Current time in UTC."""
    return datetime.now(UTC)


def stop(cluster: Cluster, store: TruthStore, now: Now = _now) -> dict[str, Any] | None:
    """Remove the active fault and close its record; does nothing when none is active."""
    if not store.active.exists():
        return None
    state = json.loads(store.active.read_text())
    cluster.delete(state["kind"], state["record"]["injection_id"])
    return store.finish(now())


def inject(
    scenario: Scenario,
    seconds: int,
    cluster: Cluster,
    store: TruthStore,
    now: Now = _now,
    sleep: Sleep = time.sleep,
) -> None:
    """Keep a fault active for `seconds`, then remove it, also on errors and Ctrl-C."""
    injection_id = store.begin(scenario, seconds)
    try:
        manifest = chaos_manifest(scenario, injection_id, seconds)
        cluster.apply(manifest)
        cluster.wait_injected(manifest["kind"], injection_id)
        store.started(now())
        print(f"{injection_id}: {scenario.id} is active for {seconds}s", flush=True)
        sleep(seconds)
    finally:
        stop(cluster, store, now)


def _kubectl(*args: str, stdin: str | None = None) -> str:
    """Run kubectl and return stdout; raises InjectorError with its message on failure."""
    result = subprocess.run(
        ["kubectl", *args], input=stdin, capture_output=True, text=True, check=False
    )
    if result.returncode != 0:
        raise InjectorError(f"kubectl {' '.join(args)}: {result.stderr.strip()}")
    return result.stdout


class KindCluster:
    """Chaos objects on the local kind cluster, through kubectl."""

    _args = ("--context", CONTEXT, "-n", CHAOS_NAMESPACE)

    def apply(self, manifest: dict[str, Any]) -> None:
        """Create a chaos object."""
        _kubectl(*self._args, "create", "-f", "-", stdin=json.dumps(manifest))

    def wait_injected(self, kind: str, name: str) -> None:
        """Wait until pods were selected and all of them have the fault."""
        for condition in ("Selected", "AllInjected"):
            resource = f"{kind.lower()}.chaos-mesh.org/{name}"
            wait = ("wait", f"--for=condition={condition}", resource, "--timeout=60s")
            _kubectl(*self._args, *wait)

    def delete(self, kind: str, name: str) -> None:
        """Delete a chaos object; its finalizer keeps it until the fault is gone."""
        resource = f"{kind.lower()}.chaos-mesh.org/{name}"
        _kubectl(*self._args, "delete", resource, "--ignore-not-found", "--timeout=90s")


def _terminate(signum: int, frame: object) -> None:
    """Turn SIGTERM into an exception so that cleanup runs."""
    raise SystemExit(128 + signum)


def main(argv: Sequence[str] | None = None) -> int:
    """Run `inject SCENARIO` or `stop`; exit 1 on a known problem, 130 on Ctrl-C."""
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    inject_parser = commands.add_parser("inject", help="inject a fault and wait until it ends")
    inject_parser.add_argument("scenario")
    inject_parser.add_argument("--duration", default="10m", help="90s, 10m, 1h (default: 10m)")
    commands.add_parser("stop", help="remove the active fault, for example after a crash")
    args = parser.parse_args(argv)
    signal.signal(signal.SIGTERM, _terminate)
    store = TruthStore()
    try:
        context = _kubectl("config", "current-context").strip()
        if context != CONTEXT:
            raise InjectorError(f"current kube context is {context}, expected {CONTEXT}; stopping")
        if args.command == "stop":
            record = stop(KindCluster(), store)
            print(f"closed: {json.dumps(record)}" if record else "no fault to record")
        else:
            seconds = parse_duration(args.duration)
            inject(load_scenario(args.scenario), seconds, KindCluster(), store)
            print(f"done; truth is in {store.records.relative_to(ROOT)}")
        return 0
    except InjectorError as err:
        print(err, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        active = store.active.exists()
        note = "run `make chaos-stop` to remove the fault" if active else "the fault was removed"
        print(f"interrupted; {note}", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
