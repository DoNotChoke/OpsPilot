"""scripts/build.py and the layout every service in services/ shares."""

import subprocess
import tomllib
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts.build import find_service, image_of, load_commands, platform_check, services

ROOT = Path(__file__).resolve().parents[1]


def rendered(service: str) -> dict[str, Any]:
    """The service's Helm chart as Kubernetes objects, by kind."""
    chart = str(ROOT / "services" / service / "chart")
    out = subprocess.run(["helm", "template", chart], capture_output=True, text=True, check=True)
    return {doc["kind"]: doc for doc in yaml.safe_load_all(out.stdout) if doc}


def test_a_service_is_found_by_either_spelling() -> None:
    """The folder has an underscore, the image a dash."""
    assert find_service("opsdata-mcp") == find_service("opsdata_mcp") == "opsdata_mcp"
    with pytest.raises(ValueError, match=r"have: .*opsdata_mcp"):
        find_service("nope")


def test_folders_without_a_chart_are_not_services() -> None:
    """`common` and the planned services are not built."""
    assert "opsdata_mcp" in services()
    assert "common" not in services()


def test_both_platforms_are_built_and_only_the_native_one_is_loaded() -> None:
    """kind cannot load an image with two platforms."""
    check = platform_check("opsdata_mcp")
    assert "linux/arm64,linux/amd64" in check
    assert "--load" not in check
    build, load = load_commands("opsdata_mcp", "opspilot")
    assert "--platform" not in build and "--load" in build
    assert load == ["kind", "load", "docker-image", image_of("opsdata_mcp"), "--name", "opspilot"]


@pytest.mark.parametrize("service", services())
def test_the_chart_runs_the_image_that_was_built(service: str) -> None:
    """The version lives in pyproject.toml; the chart must follow it."""
    project = tomllib.loads((ROOT / "services" / service / "pyproject.toml").read_text())["project"]
    [container] = rendered(service)["Deployment"]["spec"]["template"]["spec"]["containers"]
    assert container["image"] == image_of(service) == f"{project['name']}:{project['version']}"
    assert container["imagePullPolicy"] == "Never"


@pytest.mark.parametrize("service", services())
def test_every_service_is_limited_unprivileged_and_scraped(service: str) -> None:
    """CLAUDE.md section 5 for each chart."""
    objects = rendered(service)
    pod = objects["Deployment"]["spec"]["template"]["spec"]
    [container] = pod["containers"]
    assert {"cpu", "memory"} <= set(container["resources"]["requests"])
    assert "memory" in container["resources"]["limits"]
    assert container["readinessProbe"]["httpGet"]["path"] == "/healthz"
    assert container["securityContext"]["readOnlyRootFilesystem"]
    assert pod["securityContext"]["runAsNonRoot"]
    [endpoint] = objects["PodMonitor"]["spec"]["podMetricsEndpoints"]
    assert endpoint["path"] == "/metrics"


def test_opsdata_can_read_only_what_it_compares() -> None:
    """No writes, no Secrets, no events, and nothing outside the shop."""
    role = rendered("opsdata_mcp")["Role"]
    assert role["metadata"]["namespace"] == "shop"
    assert role["rules"] == [
        {
            "apiGroups": ["apps"],
            "resources": ["deployments", "replicasets"],
            "verbs": ["get", "list"],
        },
        {
            "apiGroups": [""],
            "resources": ["configmaps"],
            "resourceNames": ["flagd-config"],
            "verbs": ["get"],
        },
    ]


def test_action_mcp_can_only_patch_named_objects() -> None:
    """ADR 0005: no delete, create or exec, no Secrets, and nothing outside the shop."""
    role = rendered("action_mcp")["Role"]
    assert role["metadata"]["namespace"] == "shop"
    deployments, history, flags = role["rules"]
    assert deployments["resources"] == ["deployments"]
    assert "currency" in deployments["resourceNames"]
    assert "astronomy-db" not in deployments["resourceNames"]
    assert (flags["resources"], flags["resourceNames"]) == (["configmaps"], ["flagd-config"])
    assert deployments["verbs"] == flags["verbs"] == ["get", "patch"]
    assert (history["resources"], history["verbs"]) == (["replicasets"], ["list"])


def test_action_mcp_is_reached_only_through_the_gateway() -> None:
    """ADR 0006: otherwise a pod could apply without a key."""
    policy = rendered("action_mcp")["NetworkPolicy"]["spec"]
    assert policy["policyTypes"] == ["Ingress"]
    [rule] = policy["ingress"]
    sources = [
        source["namespaceSelector"]["matchLabels"]["kubernetes.io/metadata.name"]
        for source in rule["from"]
    ]
    assert sources == ["agentgateway", "observability"]
    assert all(source["podSelector"]["matchLabels"] for source in rule["from"])
