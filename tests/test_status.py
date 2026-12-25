import json
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from scripts.status import (
    active_profile,
    containers_missing_requests,
    load_budgets,
    main,
    namespace_totals,
    parse_quantity,
    pod_memory_request,
)

ROOT = Path(__file__).resolve().parents[1]
MI = 1024**2
GI = 1024**3

BINARY = {"Ki": 1024, "Mi": MI, "Gi": GI, "Ti": 1024**4}
DECIMAL = {"k": 10**3, "M": 10**6, "G": 10**9, "T": 10**12}


def container(name: str, memory: str | None) -> dict[str, Any]:
    """Build a container spec with an optional memory request."""
    resources = {"requests": {"memory": memory}} if memory else {}
    return {"name": name, "resources": resources}


def pod(
    name: str,
    namespace: str = "shop",
    containers: list[dict[str, Any]] | None = None,
    init: list[dict[str, Any]] | None = None,
    phase: str = "Running",
    overhead: str | None = None,
) -> dict[str, Any]:
    """Build a minimal pod object as returned by `kubectl get pods -o json`."""
    spec: dict[str, Any] = {"containers": containers or [container("app", "100Mi")]}
    if init:
        spec["initContainers"] = init
    if overhead:
        spec["overhead"] = {"memory": overhead}
    return {
        "metadata": {"name": name, "namespace": namespace},
        "spec": spec,
        "status": {"phase": phase},
    }


@pytest.mark.parametrize(
    ("quantity", "expected"),
    [
        ("128Mi", 128 * MI),
        ("1Gi", GI),
        ("1.5Gi", GI + GI // 2),
        ("500M", 500 * 10**6),
        ("1e3", 1000),
        ("2048", 2048),
        ("100m", 1),
    ],
)
def test_parse_quantity_known_forms(quantity: str, expected: int) -> None:
    """Binary, decimal, exponent, plain and milli suffixes are understood (milli rounds up)."""
    assert parse_quantity(quantity) == expected


@pytest.mark.parametrize("bad", ["", "Mi", "12Zi", "abc", "-1Gi"])
def test_parse_quantity_rejects_garbage(bad: str) -> None:
    """Malformed or negative quantities raise ValueError."""
    with pytest.raises(ValueError):
        parse_quantity(bad)


@given(n=st.integers(min_value=0, max_value=10**6), suffix=st.sampled_from(sorted(BINARY)))
def test_parse_quantity_binary_suffix_scales(n: int, suffix: str) -> None:
    """Any integer with a binary suffix equals n times the power-of-two multiplier."""
    assert parse_quantity(f"{n}{suffix}") == n * BINARY[suffix]


@given(n=st.integers(min_value=0, max_value=10**6), suffix=st.sampled_from(sorted(DECIMAL)))
def test_parse_quantity_decimal_suffix_scales(n: int, suffix: str) -> None:
    """Any integer with a decimal suffix equals n times the power-of-ten multiplier."""
    assert parse_quantity(f"{n}{suffix}") == n * DECIMAL[suffix]


def test_pod_request_sums_app_containers() -> None:
    """Regular containers add up."""
    p = pod("a", containers=[container("app", "100Mi"), container("proxy", "28Mi")])
    assert pod_memory_request(p) == 128 * MI


def test_pod_request_uses_largest_init_container_when_bigger() -> None:
    """A big one-shot init container sets the pod's effective request."""
    p = pod("a", containers=[container("app", "100Mi")], init=[container("migrate", "1Gi")])
    assert pod_memory_request(p) == GI


def test_pod_request_counts_sidecar_init_containers() -> None:
    """Init containers with restartPolicy Always run alongside the app and add to it."""
    sidecar = {**container("mesh", "50Mi"), "restartPolicy": "Always"}
    p = pod("a", containers=[container("app", "100Mi")], init=[sidecar])
    assert pod_memory_request(p) == 150 * MI


def test_pod_request_adds_runtime_overhead() -> None:
    """spec.overhead (RuntimeClass) is included."""
    p = pod("a", containers=[container("app", "100Mi")], overhead="10Mi")
    assert pod_memory_request(p) == 110 * MI


def test_missing_requests_are_reported_per_container() -> None:
    """Containers without a memory request are listed as namespace/pod/container."""
    p = pod("a", namespace="obs", containers=[container("app", "1Mi"), container("bare", None)])
    assert containers_missing_requests(p) == ["obs/a/bare"]


def test_namespace_totals_skip_finished_pods() -> None:
    """Succeeded/Failed pods hold no memory and are excluded."""
    pods = [
        pod("a", "shop"),
        pod("b", "shop"),
        pod("job", "shop", phase="Succeeded"),
        pod("c", "kube-system"),
    ]
    totals = namespace_totals(pods)
    assert totals["shop"].pods == 2
    assert totals["shop"].request_bytes == 200 * MI
    assert totals["kube-system"].pods == 1


def test_budgets_match_claude_md() -> None:
    """infra/profiles.toml carries the RAM budgets from CLAUDE.md §4."""
    budgets = load_budgets(ROOT / "infra" / "profiles.toml")
    data = {name: 12 * GI for name in ("data", "data-stream", "data-batch")}
    assert budgets == {"core": 6 * GI, "agent": 11 * GI, "ml": 10 * GI} | data


def write_pods(tmp_path: Path, pods: list[dict[str, Any]]) -> Path:
    """Dump pods in the `kubectl get pods -A -o json` list shape."""
    path = tmp_path / "pods.json"
    path.write_text(json.dumps({"kind": "List", "items": pods}))
    return path


def test_main_exits_zero_within_budget(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Under budget the report prints totals and exits 0."""
    pods_json = write_pods(tmp_path, [pod("a", containers=[container("app", "1Gi")])])
    code = main(["--profile", "core", "--pods-json", str(pods_json)])
    out = capsys.readouterr().out
    assert code == 0
    assert "shop" in out
    assert "core" in out


def test_main_exits_two_when_over_budget(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Over budget exits 2 and says so."""
    pods_json = write_pods(tmp_path, [pod("big", containers=[container("app", "7Gi")])])
    code = main(["--profile", "core", "--pods-json", str(pods_json)])
    assert code == 2
    assert "OVER BUDGET" in capsys.readouterr().out


def test_main_rejects_unknown_profile(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """An unknown profile is an error (exit 1), not a silent pass."""
    pods_json = write_pods(tmp_path, [pod("a")])
    assert main(["--profile", "foo", "--pods-json", str(pods_json)]) == 1
    assert "foo" in capsys.readouterr().err


BUDGETS = {"core": 6 * GI, "agent": 11 * GI, "data": 12 * GI, "ml": 10 * GI}


def test_active_profile_defaults_to_core_without_roots() -> None:
    """With no root apps deployed the report falls back to the core budget."""
    assert active_profile([], BUDGETS) == "core"


def test_active_profile_is_the_largest_enabled_profile() -> None:
    """`make up PROFILE=agent` also deploys root-core; agent's budget is the one that applies."""
    assert active_profile(["core", "agent"], BUDGETS) == "agent"


def test_active_profile_with_equal_budgets_is_the_outer_one() -> None:
    """data-batch includes data; profiles.toml lists the inner one first."""
    budgets = {"core": 6 * GI, "data": 12 * GI, "data-batch": 12 * GI}
    assert active_profile(["data-batch", "data", "core"], budgets) == "data-batch"
    assert active_profile(["core", "data", "data-batch"], budgets) == "data-batch"
    assert active_profile(["core", "data"], budgets) == "data"


def test_active_profile_ignores_unknown_labels() -> None:
    """A root labeled with a profile missing from profiles.toml is skipped."""
    assert active_profile(["bogus", "core"], BUDGETS) == "core"
