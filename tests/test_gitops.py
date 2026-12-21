import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts.gitops import (
    REPO_URL,
    branch_push_problem,
    load_includes,
    pending_apps,
    profile_chain,
    root_application,
)

ROOT = Path(__file__).resolve().parents[1]
CHART = ROOT / "infra" / "argocd" / "apps"


def test_chain_puts_included_profiles_first() -> None:
    """agent depends on core, so core is applied before agent."""
    assert profile_chain("agent", {"core": [], "agent": ["core"]}) == ["core", "agent"]


def test_chain_of_base_profile_is_itself() -> None:
    """A profile without includes resolves to just itself."""
    assert profile_chain("core", {"core": [], "agent": ["core"]}) == ["core"]


def test_chain_deduplicates_diamonds() -> None:
    """Shared includes appear once, before every profile that needs them."""
    includes = {"core": [], "a": ["core"], "b": ["core"], "top": ["a", "b"]}
    assert profile_chain("top", includes) == ["core", "a", "b", "top"]


def test_chain_rejects_unknown_profile() -> None:
    """An unknown profile is an error naming the profile."""
    with pytest.raises(ValueError, match="foo"):
        profile_chain("foo", {"core": []})


def test_chain_rejects_cycles() -> None:
    """Include cycles are reported instead of recursing forever."""
    with pytest.raises(ValueError, match="cycle"):
        profile_chain("a", {"a": ["b"], "b": ["a"]})


def test_profiles_toml_includes_are_consistent() -> None:
    """Every include in infra/profiles.toml names a defined profile, and agent builds on core."""
    includes = load_includes(ROOT / "infra" / "profiles.toml")
    assert set(includes) == {"core", "agent", "data", "ml"}
    assert all(dep in includes for deps in includes.values() for dep in deps)
    assert profile_chain("agent", includes) == ["core", "agent"]


def test_root_application_targets_the_apps_chart() -> None:
    """The root app renders infra/argocd/apps at the given revision for one profile."""
    app = root_application("agent", "feat/x")
    assert app["metadata"]["name"] == "root-agent"
    assert app["metadata"]["namespace"] == "argocd"
    assert app["metadata"]["labels"] == {"opspilot.io/root": "true", "opspilot.io/profile": "agent"}
    source = app["spec"]["source"]
    assert source["repoURL"] == REPO_URL
    assert source["targetRevision"] == "feat/x"
    assert source["path"] == "infra/argocd/apps"
    params = {p["name"]: p["value"] for p in source["helm"]["parameters"]}
    assert params == {"profile": "agent", "revision": "feat/x", "repoURL": REPO_URL}


def test_root_application_cascades_and_self_heals() -> None:
    """Deleting a root removes its children; drift is corrected automatically."""
    app = root_application("core", "main")
    assert "resources-finalizer.argocd.argoproj.io" in app["metadata"]["finalizers"]
    assert app["spec"]["project"] == "opspilot"
    assert app["spec"]["syncPolicy"]["automated"] == {"prune": True, "selfHeal": True}


def test_push_check_passes_when_origin_matches() -> None:
    """A branch whose origin head equals the local head is deployable."""
    assert branch_push_problem("feat/x", "abc123", "abc123") is None


def test_push_check_flags_branch_missing_on_origin() -> None:
    """A branch that was never pushed tells the user how to push it."""
    problem = branch_push_problem("feat/x", "abc123", None)
    assert problem is not None
    assert "git push -u origin feat/x" in problem


def test_push_check_flags_unpushed_commits() -> None:
    """Local commits not yet on origin would not be deployed, so they block."""
    problem = branch_push_problem("feat/x", "abc123", "def456")
    assert problem is not None
    assert "unpushed" in problem


def test_push_check_flags_detached_head() -> None:
    """A detached HEAD has no branch ArgoCD could track."""
    problem = branch_push_problem("HEAD", "abc123", None)
    assert problem is not None
    assert "detached" in problem


def app(name: str, sync: str, health: str, revision: str = "abc") -> dict[str, Any]:
    """Build the parts of an ArgoCD Application status that readiness looks at."""
    return {
        "metadata": {"name": name},
        "status": {"sync": {"status": sync, "revision": revision}, "health": {"status": health}},
    }


def test_pending_is_empty_when_all_synced_healthy_at_revision() -> None:
    """Every app Synced + Healthy at the pushed commit means the profile is up."""
    assert pending_apps([app("root-core", "Synced", "Healthy")], "abc") == []


def test_pending_lists_unsynced_unhealthy_or_stale_apps() -> None:
    """Out-of-sync, unhealthy and old-revision apps are all reported by name."""
    apps = [
        app("a", "OutOfSync", "Healthy"),
        app("b", "Synced", "Progressing"),
        app("c", "Synced", "Healthy", revision="old"),
        app("d", "Synced", "Healthy"),
    ]
    pending = pending_apps(apps, "abc")
    assert [line.split(":")[0] for line in pending] == ["a", "b", "c"]


def test_pending_skips_revision_check_without_a_sha() -> None:
    """When the origin commit is unknown only sync and health matter."""
    assert pending_apps([app("a", "Synced", "Healthy", revision="old")], None) == []


def test_pending_handles_apps_without_status_yet() -> None:
    """A freshly created app has no status block and is still pending."""
    assert pending_apps([{"metadata": {"name": "new"}}], None) == ["new: Unknown/Unknown"]


def test_pending_lists_children_a_root_declares_but_are_missing() -> None:
    """A synced root whose child Application does not exist yet is not done."""
    root = app("root-core", "Synced", "Healthy")
    root["status"]["resources"] = [
        {"kind": "Application", "name": "nginx-smoke"},
        {"kind": "ConfigMap", "name": "ignored"},
    ]
    assert pending_apps([root], "abc") == ["nginx-smoke: not created"]
    assert pending_apps([root, app("nginx-smoke", "Synced", "Healthy")], "abc") == []


def render_chart(profile: str) -> list[dict[str, Any]]:
    """Render the apps chart for one profile and parse the manifests."""
    out = subprocess.run(
        ["helm", "template", "root", str(CHART), "--set", f"profile={profile}"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return [doc for doc in yaml.safe_load_all(out) if doc]


@pytest.mark.skipif(shutil.which("helm") is None, reason="helm not installed; chart not rendered")
@pytest.mark.parametrize("profile", ["core", "agent", "data", "ml"])
def test_chart_renders_well_formed_child_apps(profile: str) -> None:
    """Every child app is labeled, cascades on delete, uses the opspilot project and auto-syncs."""
    for app in render_chart(profile):
        assert app["kind"] == "Application"
        assert app["metadata"]["labels"]["opspilot.io/profile"] == profile
        assert "resources-finalizer.argocd.argoproj.io" in app["metadata"]["finalizers"]
        assert app["spec"]["project"] == "opspilot"
        assert app["spec"]["syncPolicy"]["automated"]["prune"] is True


def test_component_paths_exist_in_repo() -> None:
    """Each component path in the chart values points at a real directory with manifests."""
    values = yaml.safe_load((CHART / "values.yaml").read_text())
    for components in values["components"].values():
        for component in components or []:
            path = ROOT / component["path"]
            assert path.is_dir(), component["path"]
            assert any(path.glob("*.yaml")), component["path"]
