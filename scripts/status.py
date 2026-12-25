"""`make status`: requests.memory per namespace vs the profile budget."""

import argparse
import json
import math
import re
import subprocess
import sys
import tomllib
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
GIB = 1024**3
MIB = 1024**2
SYSTEM_NAMESPACES = {"kube-system", "local-path-storage"}
FINISHED_PHASES = {"Succeeded", "Failed"}

_SUFFIXES: dict[str, Decimal] = {
    "Ki": Decimal(1024),
    "Mi": Decimal(1024**2),
    "Gi": Decimal(1024**3),
    "Ti": Decimal(1024**4),
    "Pi": Decimal(1024**5),
    "Ei": Decimal(1024**6),
    "n": Decimal("1e-9"),
    "u": Decimal("1e-6"),
    "m": Decimal("1e-3"),
    "": Decimal(1),
    "k": Decimal(10**3),
    "M": Decimal(10**6),
    "G": Decimal(10**9),
    "T": Decimal(10**12),
    "P": Decimal(10**15),
    "E": Decimal(10**18),
}
_QUANTITY = re.compile(
    r"^(\d+(?:\.\d*)?|\.\d+)(?:[eE]([+-]?\d+)|(Ki|Mi|Gi|Ti|Pi|Ei|[numkMGTPE]))?$"
)

Pod = Mapping[str, Any]


@dataclass
class NamespaceUsage:
    """Running pod count and summed effective memory requests of one namespace."""

    pods: int = 0
    request_bytes: int = 0


def parse_quantity(quantity: str) -> int:
    """Convert a Kubernetes quantity (e.g. `128Mi`, `1e3`, `100m`) to bytes, rounding up."""
    match = _QUANTITY.match(quantity.strip())
    if not match:
        raise ValueError(f"invalid quantity: {quantity!r}")
    number, exponent, suffix = match.groups()
    value = Decimal(number) * (
        Decimal(10) ** int(exponent) if exponent else _SUFFIXES[suffix or ""]
    )
    return math.ceil(value)


def _memory_request(container: Mapping[str, Any]) -> int:
    """Memory request of one container in bytes, 0 if unset."""
    memory = container.get("resources", {}).get("requests", {}).get("memory")
    return parse_quantity(memory) if memory else 0


def pod_memory_request(pod: Pod) -> int:
    """Effective pod memory request: max(app + sidecars, init phases) + overhead."""
    spec = pod.get("spec", {})
    app = sum(_memory_request(c) for c in spec.get("containers", []))
    sidecars_so_far = 0
    init_peak = 0
    for init in spec.get("initContainers", []):
        if init.get("restartPolicy") == "Always":
            sidecars_so_far += _memory_request(init)
        else:
            init_peak = max(init_peak, _memory_request(init) + sidecars_so_far)
    overhead = spec.get("overhead", {}).get("memory")
    return max(app + sidecars_so_far, init_peak) + (parse_quantity(overhead) if overhead else 0)


def containers_missing_requests(pod: Pod) -> list[str]:
    """List `namespace/pod/container` for containers without a memory request."""
    meta = pod.get("metadata", {})
    spec = pod.get("spec", {})
    containers = [*spec.get("initContainers", []), *spec.get("containers", [])]
    return [
        f"{meta.get('namespace')}/{meta.get('name')}/{c.get('name')}"
        for c in containers
        if not _memory_request(c)
    ]


def _is_active(pod: Pod) -> bool:
    """True unless the pod already finished."""
    return pod.get("status", {}).get("phase") not in FINISHED_PHASES


def namespace_totals(pods: Iterable[Pod]) -> dict[str, NamespaceUsage]:
    """Sum effective memory requests of active pods per namespace."""
    totals: dict[str, NamespaceUsage] = {}
    for pod in filter(_is_active, pods):
        usage = totals.setdefault(pod["metadata"]["namespace"], NamespaceUsage())
        usage.pods += 1
        usage.request_bytes += pod_memory_request(pod)
    return totals


def load_budgets(path: Path) -> dict[str, int]:
    """Read profile budgets (GiB in file) as bytes."""
    profiles = tomllib.loads(path.read_text())["profiles"]
    return {name: int(Decimal(str(p["budget_gib"])) * GIB) for name, p in profiles.items()}


def active_profile(root_profiles: Iterable[str], budgets: Mapping[str, int]) -> str:
    """The enabled profile with the largest budget, the last in the file if equal; else core."""
    enabled = set(root_profiles)
    known = [p for p in reversed(list(budgets)) if p in enabled]
    return max(known, key=lambda p: budgets[p]) if known else "core"


def _fetch_root_profiles(context: str) -> list[str]:
    """Read profile labels of the ArgoCD root Applications (empty if ArgoCD is absent)."""
    cmd = ["kubectl", "--context", context, "-n", "argocd", "get", "applications"]
    cmd += ["-l", "opspilot.io/root=true", "-o", "json"]
    result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        return []
    items = json.loads(result.stdout)["items"]
    return [str(a["metadata"]["labels"].get("opspilot.io/profile", "")) for a in items]


def _fetch_pods(context: str, pods_json: Path | None) -> list[Pod]:
    """Load pods from a JSON file or from `kubectl get pods -A`."""
    if pods_json:
        raw = pods_json.read_text()
    else:
        cmd = ["kubectl", "--context", context, "get", "pods", "-A", "-o", "json"]
        raw = subprocess.run(cmd, capture_output=True, text=True, check=True).stdout
    items: list[Pod] = json.loads(raw)["items"]
    return items


def _render(
    profile: str, budget: int, totals: Mapping[str, NamespaceUsage], missing: Sequence[str]
) -> str:
    """Format the namespace table, total vs budget and missing-request warnings."""
    total = sum(u.request_bytes for u in totals.values())
    pods = sum(u.pods for u in totals.values())
    verdict = "OK" if total <= budget else "OVER BUDGET"
    lines = [f"Profile: {profile} (budget {budget / GIB:.1f} GiB)", ""]
    lines.append(f"{'NAMESPACE':<24}{'PODS':>6}{'REQUESTS':>14}")
    for ns, usage in sorted(totals.items(), key=lambda kv: -kv[1].request_bytes):
        lines.append(f"{ns:<24}{usage.pods:>6}{usage.request_bytes / MIB:>11.0f} Mi")
    lines.append("-" * 44)
    lines.append(
        f"{'TOTAL':<24}{pods:>6}{total / GIB:>10.2f} GiB / {budget / GIB:.1f} GiB "
        f"({total / budget:.0%}) {verdict}"
    )
    if missing:
        lines.append("")
        lines.append(f"Warning: {len(missing)} containers have no requests.memory set:")
        lines.extend(f"  - {name}" for name in missing[:15])
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    """Print the report; exit 0 within budget, 2 over budget, 1 on error."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--context", default="kind-opspilot")
    parser.add_argument("--profile", help="budget to compare against (default: enabled profile)")
    parser.add_argument("--profiles", type=Path, default=ROOT / "infra" / "profiles.toml")
    parser.add_argument("--pods-json", type=Path, help="read pods from a file instead of kubectl")
    args = parser.parse_args(argv)

    budgets = load_budgets(args.profiles)
    if args.profile is None:
        roots = [] if args.pods_json else _fetch_root_profiles(args.context)
        args.profile = active_profile(roots, budgets)
    if args.profile not in budgets:
        print(f"unknown profile: {args.profile} (available: {', '.join(budgets)})", file=sys.stderr)
        return 1
    try:
        pods = _fetch_pods(args.context, args.pods_json)
    except subprocess.CalledProcessError as err:
        print(f"kubectl failed (context {args.context}): {err.stderr.strip()}", file=sys.stderr)
        return 1

    active = [p for p in pods if _is_active(p)]
    missing = [
        name
        for p in active
        if p["metadata"]["namespace"] not in SYSTEM_NAMESPACES
        for name in containers_missing_requests(p)
    ]
    totals = namespace_totals(active)
    budget = budgets[args.profile]
    print(_render(args.profile, budget, totals, missing))
    return 0 if sum(u.request_bytes for u in totals.values()) <= budget else 2


if __name__ == "__main__":
    sys.exit(main())
