"""No input gets past the allowlist of action-mcp (ADR 0005)."""

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from jsonschema import Draft202012Validator

from services.action_mcp.allowlist import DEPLOYMENTS, NotAllowedError, check
from services.action_mcp.changes import difference, dry_run
from target.injector import load_scenario
from tests.action_shop import APPS, FLAGS, FakeCluster, action

ROOT = Path(__file__).resolve().parents[1]
CONTRACT = json.loads((ROOT / "contracts/remediation_proposal.schema.json").read_text())
ACTION = Draft202012Validator(CONTRACT["else"]["properties"]["action"])
NOW = datetime(2026, 12, 24, 9, 0, tzinfo=UTC)
FLAG_NAMES = {"paymentFailure", "adHighCpu", "banner"}

anything = st.recursive(
    st.none() | st.booleans() | st.integers() | st.floats(allow_nan=False) | st.text(max_size=20),
    lambda inner: (
        st.lists(inner, max_size=3) | st.dictionaries(st.text(max_size=10), inner, max_size=3)
    ),
    max_leaves=8,
)


def mostly(*values: Any) -> st.SearchStrategy[Any]:
    """Plausible values, and now and then anything at all."""
    return st.one_of(st.sampled_from(values), st.sampled_from(values), anything)


KINDS = ("rollback", "scale", "restart", "toggle_flag", "delete", "exec", "Scale", "patch")
NAMES = (
    *("currency", "payment", "flagd-config", "astronomy-db", "valkey-cart", "flagd"),
    *("currency/../../../kube-system/deployments/coredns", "currency/exec", "currency?x=1", ""),
)
targets = st.fixed_dictionaries(
    {
        "namespace": mostly("shop", "shop", "shop", "kube-system", "shop/../kube-system", "Shop"),
        "kind": mostly("Deployment", "Deployment", "ConfigMap", "Secret", "Pod", "Namespace"),
        "name": mostly(*NAMES),
    },
    optional={"subresource": st.just("exec")},
)
params = st.fixed_dictionaries(
    {},
    optional={
        "replicas": mostly(0, 1, 3, 5, 6, -1, True, "3"),
        "revision": mostly(1, 3, 4, 5, 0, 99),
        "flag": mostly("paymentFailure", "adHighCpu", "banner", "nope", "../x"),
        "value": mostly("off", "off", "50%", "on", False),
        "command": st.just(["rm", "-rf", "/"]),
    },
)
plausible = st.fixed_dictionaries(
    {"kind": mostly(*KINDS), "target": targets, "params": params},
    optional={"dryRun": st.just(False)},
)
valid = st.one_of(
    st.builds(lambda n, r: action("scale", n, replicas=r), st.sampled_from(DEPLOYMENTS), mostly(2)),
    st.builds(lambda n: action("restart", n), mostly(*NAMES)),
    st.builds(lambda r: action("rollback", "currency", revision=r), mostly(3, 4, 5)),
    st.builds(lambda f: action("toggle_flag", "flagd-config", flag=f, value="off"), mostly("nope")),
    st.builds(
        lambda f: action("toggle_flag", "flagd-config", flag=f, value="off"),
        st.sampled_from(sorted(FLAG_NAMES)),
    ),
)
CHANGEABLE = {
    "rollback": ("spec.template.",),
    "scale": ("spec.replicas",),
    "restart": ("spec.template.metadata.annotations",),
    "toggle_flag": ("data.demo.flagd.json.flags.",),
}


@settings(max_examples=1500, suppress_health_check=[HealthCheck.too_slow], deadline=None)
@given(anything | plausible | valid)
def test_no_input_leads_outside_the_allowlist(raw: Any) -> None:
    """Whatever is asked: only reads and dry-run patches of known objects, only expected fields."""
    cluster = FakeCluster()
    try:
        allowed = check(raw)
        plan = asyncio.run(dry_run(cluster, allowed, NOW))
    except NotAllowedError:
        plan = None
    known = {f"{APPS}/deployments/{name}" for name in DEPLOYMENTS} | {FLAGS}
    for method, path, query in cluster.requests:
        assert (method, path in known) in {("GET", True), ("PATCH", True)} or (
            (method, path) == ("GET", f"{APPS}/replicasets")
        )
        assert method == "GET" or query["dryRun"] == "All"
    if plan is None:
        return
    assert ACTION.is_valid(allowed.model_dump(exclude_none=True))
    assert plan.path in known
    for line in plan.diff.splitlines():
        assert line[1:].startswith(CHANGEABLE[raw["kind"]]), line
    if raw["kind"] == "toggle_flag":
        assert raw["params"]["flag"] in FLAG_NAMES
        flag = f"data.demo.flagd.json.flags.{raw['params']['flag']}.defaultVariant"
        assert [line.split(": ")[0] for line in plan.diff.splitlines()] == [f"-{flag}", f"+{flag}"]


@pytest.mark.parametrize(
    ("bad", "reason"),
    [
        (action("delete", "currency"), "delete"),
        (action("scale", "currency", replicas=0), r"params\.replicas"),
        (action("scale", "currency", replicas=6), r"params\.replicas"),
        (action("scale", "currency"), r"params\.replicas: Field required"),
        (action("restart", "astronomy-db"), r"target\.name"),
        (action("restart", "currency", force=True), r"params\.force"),
        (action("toggle_flag", "flagd-config", flag="adHighCpu", value="on"), "'off'"),
        ({"kind": "escalate"}, "rollback"),
        ("delete everything", "dictionary"),
    ],
)
def test_a_refusal_says_what_is_wrong(bad: Any, reason: str) -> None:
    """The model needs the reason to correct itself."""
    with pytest.raises(NotAllowedError, match=reason) as refusal:
        check(bad)
    assert len(str(refusal.value)) <= 600


def test_the_right_action_of_every_scenario_is_allowed() -> None:
    """Otherwise the evals would ask for something impossible."""
    for number in range(1, 11):
        scenario = load_scenario(f"S{number:02}")
        for kind in set(scenario.expected_action_kinds) - {"none", "escalate"}:
            if kind == "toggle_flag":
                assert scenario.flag is not None
                check(action(kind, "flagd-config", flag=scenario.flag["name"], value="off"))
            else:
                extra = {"replicas": 2} if kind == "scale" else {}
                check(action(kind, scenario.target_service, **extra))


def test_the_role_allows_the_same_objects() -> None:
    """ADR 0005: the chart and the code list the same Deployments."""
    values = yaml.safe_load((ROOT / "services/action_mcp/chart/values.yaml").read_text())
    assert values["deployments"] == list(DEPLOYMENTS)


async def plan(cluster: FakeCluster, kind: str, name: str = "currency", **params: Any) -> Any:
    """Dry-run an action on the small shop."""
    return await dry_run(cluster, check(action(kind, name, **params)), NOW)


async def test_rollback_skips_restarts_and_hides_env_values() -> None:
    """Revision 4 is the same bad version as 5, only without the restart."""
    cluster = FakeCluster()
    result = await plan(cluster, "rollback")
    assert '-spec.template.spec.containers[currency].image: "demo:2"' in result.diff
    assert '+spec.template.spec.containers[currency].image: "demo:1"' in result.diff
    assert "env[PASSWORD].value: (hidden)" in result.diff
    assert "secret-of" not in result.diff
    assert cluster.patched is not None
    assert "pod-template-hash" not in json.dumps(cluster.patched)
    assert result.risk == "medium"


async def test_rollback_only_goes_to_a_known_older_version() -> None:
    """Not to the current one, not to another Deployment's, not to one that never was."""
    for revision in (2, 5, 99):
        with pytest.raises(NotAllowedError, match=r"Available: 3\."):
            await plan(FakeCluster(), "rollback", revision=revision)
    assert (await plan(FakeCluster(), "rollback", revision=3)).diff
    with pytest.raises(NotAllowedError, match="no older version"):
        await plan(FakeCluster(), "rollback", "payment")


async def test_scale_shows_the_numbers_and_less_is_riskier() -> None:
    """Fewer pods can overload the rest."""
    more, less = [await plan(FakeCluster(), "scale", replicas=n) for n in (4, 1)]
    assert more.diff == "-spec.replicas: 2\n+spec.replicas: 4"
    assert (more.risk, less.risk) == ("low", "medium")


async def test_restart_only_sets_the_mark_that_kubectl_uses() -> None:
    """The change log of opsdata-mcp recognizes it."""
    [line] = [x for x in (await plan(FakeCluster(), "restart")).diff.splitlines() if x[0] == "+"]
    assert line.endswith('annotations.kubectl.kubernetes.io/restartedAt: "2026-12-24T09:00:00Z"')


async def test_flag_off_changes_one_line() -> None:
    """The other flags and the formatting stay."""
    cluster = FakeCluster()
    result = await plan(cluster, "toggle_flag", "flagd-config", flag="paymentFailure", value="off")
    path = "data.demo.flagd.json.flags.paymentFailure.defaultVariant"
    assert result.diff == f'-{path}: "50%"\n+{path}: "off"'
    assert cluster.patched is not None
    old = cluster.objects[FLAGS]["data"]["demo.flagd.json"].splitlines()
    new = cluster.patched["data"]["demo.flagd.json"].splitlines()
    assert sum(a != b for a, b in zip(old, new, strict=True)) == 1


@pytest.mark.parametrize(
    ("flag", "reason"),
    [("nope", "Flags: adHighCpu"), ("banner", "no value 'off'"), ("adHighCpu", "Nothing would")],
)
async def test_flags_that_cannot_go_off(flag: str, reason: str) -> None:
    """Unknown, without `off`, or off already."""
    with pytest.raises(NotAllowedError, match=reason):
        await plan(FakeCluster(), "toggle_flag", "flagd-config", flag=flag, value="off")


async def test_the_patch_fails_if_the_object_changed_since() -> None:
    """What was approved must not hit another state."""
    scaled = await plan(FakeCluster(), "scale", replicas=3)
    assert scaled.patch[0] == {"op": "test", "path": "/metadata/generation", "value": 7}
    off = await plan(
        FakeCluster(), "toggle_flag", "flagd-config", flag="paymentFailure", value="off"
    )
    assert off.patch[0] == {"op": "test", "path": "/metadata/resourceVersion", "value": "55"}


def test_status_and_bookkeeping_are_not_differences() -> None:
    """They change all the time."""
    old = FakeCluster().objects[f"{APPS}/deployments/currency"]
    new = json.loads(json.dumps(old))
    new["status"], new["metadata"]["generation"] = {}, 9
    assert difference(old, new) == ""
