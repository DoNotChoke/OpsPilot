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
FLAGS_KEY = "demo.flagd.json"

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
CHAOS_KINDS = {"NetworkChaos", "DNSChaos", "StressChaos", "PodChaos"}
UNITS = {"s": 1, "m": 60, "h": 3600}

Now = Callable[[], datetime]
Sleep = Callable[[float], None]


class InjectorError(Exception):
    """A problem to show to the user without a traceback."""


@dataclass(frozen=True)
class Scenario:
    """One fault (exactly one of chaos, flag, image) with the labels used to score agents."""

    id: str
    target_service: str
    fault_type: str
    expected_action_kinds: list[str]
    params: dict[str, Any]
    chaos: dict[str, Any] | None = None
    flag: dict[str, str] | None = None
    image: dict[str, str] | None = None


class Cluster(Protocol):
    """What the injector needs from the cluster."""

    def apply(self, manifest: dict[str, Any]) -> None:
        """Create a chaos object."""

    def wait_injected(self, kind: str, name: str) -> None:
        """Return once the fault is active on every selected pod."""

    def delete(self, kind: str, name: str) -> None:
        """Remove a chaos object and wait until the fault is gone."""

    def get_flag(self, name: str) -> str:
        """Configured variant of a feature flag."""

    def set_flag(self, name: str, variant: str) -> None:
        """Change a feature flag and return once flagd serves the new variant."""

    def get_image(self, deployment: str) -> str:
        """Image of a shop deployment."""

    def set_image(self, deployment: str, image: str) -> None:
        """Deploy another image."""

    def wait_image_error(self, deployment: str) -> None:
        """Return once a pod of the deployment cannot pull its image."""

    def wait_rollout(self, deployment: str) -> None:
        """Return once all pods of the deployment are ready."""

    def restart(self, deployment: str) -> None:
        """Replace the pods of a deployment."""


def _check(scenario: Scenario) -> None:
    """Reject labels outside the contract and faults that could reach beyond the shop."""
    if scenario.fault_type not in FAULT_TYPES:
        raise InjectorError(f"{scenario.id}: unknown fault_type {scenario.fault_type!r}")
    kinds = set(scenario.expected_action_kinds)
    if not kinds or not kinds <= ACTION_KINDS:
        raise InjectorError(f"{scenario.id}: bad expected_action_kinds {sorted(kinds)}")
    faults = [f for f in (scenario.chaos, scenario.flag, scenario.image) if f is not None]
    if len(faults) != 1:
        raise InjectorError(f"{scenario.id}: exactly one of chaos, flag or image is needed")
    if scenario.flag is not None and set(scenario.flag) - {"restart"} != {"name", "variant"}:
        raise InjectorError(f"{scenario.id}: flag needs name and variant, and may have restart")
    if scenario.image is not None and set(scenario.image) != {"deployment", "image"}:
        raise InjectorError(f"{scenario.id}: image must have exactly deployment and image")
    if scenario.chaos is not None:
        _check_chaos(scenario.id, scenario.chaos)


def _check_chaos(scenario_id: str, chaos: dict[str, Any]) -> None:
    """Reject chaos objects that select anything outside the shop."""
    if set(chaos) - {"repeat"} != {"kind", "spec"}:
        raise InjectorError(f"{scenario_id}: chaos needs kind and spec, and may have repeat")
    if chaos["kind"] not in CHAOS_KINDS:
        raise InjectorError(f"{scenario_id}: chaos kind must be one of {sorted(CHAOS_KINDS)}")
    if "repeat" in chaos:
        parse_duration(chaos["repeat"])
    spec = chaos["spec"]
    selectors = [spec.get("selector")]
    if "target" in spec:
        selectors.append(spec["target"].get("selector"))
    for selector in selectors:
        if (selector or {}).get("namespaces") != [SHOP]:
            raise InjectorError(f"{scenario_id}: every selector must be limited to [{SHOP}]")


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


def chaos_manifest(chaos: dict[str, Any], injection_id: str, seconds: int) -> dict[str, Any]:
    """Build the chaos object: a schedule if the fault repeats, else one that ends by itself."""
    kind, spec = chaos["kind"], {**chaos["spec"], "duration": f"{seconds}s"}
    if "repeat" in chaos:
        spec = {
            "schedule": f"@every {chaos['repeat']}",
            "type": kind,
            "historyLimit": 1,
            "concurrencyPolicy": "Forbid",
            kind[0].lower() + kind[1:]: chaos["spec"],
        }
        kind = "Schedule"
    return {
        "apiVersion": "chaos-mesh.org/v1alpha1",
        "kind": kind,
        "metadata": {"name": injection_id, "namespace": CHAOS_NAMESPACE},
        "spec": spec,
    }


def with_variant(text: str, name: str, variant: str) -> str:
    """Return the flagd config with one flag's default variant changed, formatting untouched."""
    config = json.loads(text)
    flag = config["flags"].get(name)
    if flag is None or variant not in flag["variants"]:
        raise InjectorError(f"flag {name!r} with variant {variant!r} does not exist")
    flag["defaultVariant"] = variant
    return json.dumps(config, indent=2, ensure_ascii=False) + "\n"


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

    def begin(self, scenario: Scenario, seconds: int, undo: dict[str, Any]) -> str:
        """Reserve the next id and save how to undo; refuses while another fault is active."""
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
        state = {"undo": undo, "seconds": seconds, "record": record}
        self.active.parent.mkdir(parents=True, exist_ok=True)
        try:
            with self.active.open("x") as file:
                json.dump(state, file)
        except FileExistsError:
            self.check_idle()
            raise
        return injection_id

    def check_idle(self) -> None:
        """Raise if an injection is still active."""
        if self.active.exists():
            running = json.loads(self.active.read_text())["record"]
            raise InjectorError(
                f"{running['injection_id']} ({running['scenario_id']}) is still active; "
                "wait for it or run `make chaos-stop`"
            )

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
            if state["undo"].get("chaos", "Schedule") != "Schedule":  # these end by themselves
                limit = datetime.fromisoformat(started) + timedelta(seconds=state["seconds"])
                moment = min(moment, limit)
            record["t_end"] = _utc(moment)
            if record["injection_id"] not in self._ids():
                with self.records.open("a") as file:
                    file.write(json.dumps(record) + "\n")
        self.active.unlink()
        return record if started is not None else None


def _now() -> datetime:
    """Current time in UTC."""
    return datetime.now(UTC)


def _plan_undo(scenario: Scenario, cluster: Cluster) -> dict[str, Any]:
    """Describe how to undo the fault; refuses if the shop already has it."""
    if scenario.chaos is not None:
        if "repeat" in scenario.chaos:  # crashes: a fresh pod skips the restart back-off
            return {"chaos": "Schedule", "restart": scenario.target_service}
        return {"chaos": scenario.chaos["kind"]}
    if scenario.flag is not None:
        name = scenario.flag["name"]
        original = cluster.get_flag(name)
        if original != "off":
            raise InjectorError(f"the shop is not healthy: flag {name} is {original!r}, not 'off'")
        return {"flag": {**scenario.flag, "variant": original}}
    assert scenario.image is not None
    deployment = scenario.image["deployment"]
    original = cluster.get_image(deployment)
    if original == scenario.image["image"]:
        raise InjectorError(f"the shop is not healthy: {deployment} already runs {original}")
    return {"image": {"deployment": deployment, "image": original}}


def _start(scenario: Scenario, injection_id: str, seconds: int, cluster: Cluster) -> None:
    """Apply the fault and return once it is in effect."""
    if scenario.chaos is not None:
        manifest = chaos_manifest(scenario.chaos, injection_id, seconds)
        cluster.apply(manifest)
        cluster.wait_injected(manifest["kind"], injection_id)
    elif scenario.flag is not None:
        cluster.set_flag(scenario.flag["name"], scenario.flag["variant"])
    elif scenario.image is not None:
        cluster.set_image(scenario.image["deployment"], scenario.image["image"])
        cluster.wait_image_error(scenario.image["deployment"])


def _undo(undo: dict[str, Any], injection_id: str, cluster: Cluster) -> None:
    """Put the shop back as it was; safe to repeat, and after an agent already fixed it."""
    if "chaos" in undo:
        cluster.delete(undo["chaos"], injection_id)
        if "restart" in undo:
            cluster.restart(undo["restart"])
            cluster.wait_rollout(undo["restart"])
    elif "flag" in undo:
        flag = undo["flag"]
        cluster.set_flag(flag["name"], flag["variant"])
        if "restart" in flag:
            cluster.restart(flag["restart"])
            cluster.wait_rollout(flag["restart"])
    else:
        image = undo["image"]
        cluster.set_image(image["deployment"], image["image"])
        cluster.wait_rollout(image["deployment"])


def stop(cluster: Cluster, store: TruthStore, now: Now = _now) -> dict[str, Any] | None:
    """Remove the active fault and close its record; does nothing when none is active."""
    if not store.active.exists():
        return None
    state = json.loads(store.active.read_text())
    _undo(state["undo"], state["record"]["injection_id"], cluster)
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
    store.check_idle()
    injection_id = store.begin(scenario, seconds, _plan_undo(scenario, cluster))
    try:
        _start(scenario, injection_id, seconds, cluster)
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


def _until(check: Callable[[], bool], timeout: float, what: str) -> None:
    """Poll until `check` holds; raises when it takes too long."""
    deadline = time.monotonic() + timeout
    while not check():
        if time.monotonic() > deadline:
            raise InjectorError(f"timed out after {timeout:.0f}s waiting for {what}")
        time.sleep(1)


class KindCluster:
    """The local kind cluster, through kubectl."""

    _args = ("--context", CONTEXT, "-n", CHAOS_NAMESPACE)
    _shop = ("--context", CONTEXT, "-n", SHOP)

    def apply(self, manifest: dict[str, Any]) -> None:
        """Create a chaos object."""
        _kubectl(*self._args, "create", "-f", "-", stdin=json.dumps(manifest))

    def wait_injected(self, kind: str, name: str) -> None:
        """Wait until pods were selected and all of them have the fault."""
        if kind == "Schedule":
            return self._wait_first_run(name)
        for condition in ("Selected", "AllInjected"):
            resource = f"{kind.lower()}.chaos-mesh.org/{name}"
            wait = ("wait", f"--for=condition={condition}", resource, "--timeout=60s")
            _kubectl(*self._args, *wait)

    def _wait_first_run(self, name: str) -> None:
        """Wait until a fault created by the schedule has hit its pods."""
        schedule = _kubectl(*self._args, "get", f"schedule.chaos-mesh.org/{name}", "-o", "json")
        kind = json.loads(schedule)["spec"]["type"].lower()

        def ran() -> bool:
            """Whether any run is, or was, injected."""
            get = ("get", f"{kind}.chaos-mesh.org", "-l", f"managed-by={name}", "-o", "json")
            runs = json.loads(_kubectl(*self._args, *get))["items"]
            conditions = [c for r in runs for c in r.get("status", {}).get("conditions", [])]
            done = {"AllInjected", "AllRecovered"}
            return any(c["type"] in done and c["status"] == "True" for c in conditions)

        _until(ran, 90, f"the first run of {name}")

    def delete(self, kind: str, name: str) -> None:
        """Delete a chaos object; its finalizer keeps it until the fault is gone."""
        resource = f"{kind.lower()}.chaos-mesh.org/{name}"
        _kubectl(*self._args, "delete", resource, "--ignore-not-found", "--timeout=90s")

    def _flags(self) -> str:
        """The flagd config as text."""
        config = json.loads(_kubectl(*self._shop, "get", "configmap", "flagd-config", "-o", "json"))
        return str(config["data"][FLAGS_KEY])

    def get_flag(self, name: str) -> str:
        """Configured variant of a feature flag."""
        flags = json.loads(self._flags())["flags"]
        if name not in flags:
            raise InjectorError(f"flag {name!r} does not exist")
        return str(flags[name]["defaultVariant"])

    def set_flag(self, name: str, variant: str) -> None:
        """Change a flag, then ask flagd until it serves the variant."""
        patch = json.dumps({"data": {FLAGS_KEY: with_variant(self._flags(), name, variant)}})
        target = ("patch", "configmap", "flagd-config", "--type=merge")
        _kubectl(*self._shop, *target, "--patch-file=/dev/stdin", stdin=patch)
        # A changed pod annotation makes the kubelet refresh the mounted ConfigMap in about a
        # second; otherwise it takes up to a minute.
        flagd = ("annotate", "pods", "-l", "app.kubernetes.io/name=flagd", "--overwrite")
        _kubectl(*self._shop, *flagd, f"config-checked-at={time.time_ns()}")
        url = f"/api/v1/namespaces/{SHOP}/services/flagd:8016/proxy/ofrep/v1/evaluate/flags/{name}"

        def served() -> bool:
            """Whether flagd has loaded the new config."""
            answer = _kubectl(*self._shop, "create", "--raw", url, "-f", "-", stdin="{}")
            return bool(json.loads(answer)["variant"] == variant)

        _until(served, 150, f"flagd to serve {name}={variant}")

    def get_image(self, deployment: str) -> str:
        """Image of the container named like its deployment."""
        path = f'jsonpath={{.spec.template.spec.containers[?(@.name=="{deployment}")].image}}'
        return _kubectl(*self._shop, "get", "deployment", deployment, "-o", path)

    def set_image(self, deployment: str, image: str) -> None:
        """Deploy another image."""
        _kubectl(*self._shop, "set", "image", f"deployment/{deployment}", f"{deployment}={image}")

    def wait_image_error(self, deployment: str) -> None:
        """Wait until a pod reports that its image cannot be pulled."""
        path = "jsonpath={.items[*].status.containerStatuses[*].state.waiting.reason}"
        label = f"app.kubernetes.io/name={deployment}"

        def failing() -> bool:
            """Whether any pod is stuck on its image."""
            reasons = _kubectl(*self._shop, "get", "pods", "-l", label, "-o", path)
            return "ErrImagePull" in reasons or "ImagePullBackOff" in reasons

        _until(failing, 60, f"the image error of {deployment}")

    def wait_rollout(self, deployment: str) -> None:
        """Wait until all pods of the deployment are ready."""
        _kubectl(*self._shop, "rollout", "status", f"deployment/{deployment}", "--timeout=120s")

    def restart(self, deployment: str) -> None:
        """Delete the pods, so the deployment's template (and git diff) stays the same."""
        _kubectl(*self._shop, "delete", "pods", "-l", f"app.kubernetes.io/name={deployment}")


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
