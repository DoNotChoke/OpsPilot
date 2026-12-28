import hashlib
import json
import re
import shutil
import ssl
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts.gitops import (
    GATEWAY_CLIENTS,
    POSTGRES_ROLES,
    REPO_URL,
    S3_CLIENTS,
    S3_READERS,
    TRINO_USERS,
    alert_bridge_secret,
    branch_push_problem,
    conflicting,
    database_secret,
    gateway_clients_secret,
    grafana_admin_secret,
    kagent_secrets,
    lakekeeper_secret,
    load_includes,
    load_without,
    model_objects,
    pending_apps,
    postgres_roles_secret,
    profile_chain,
    remediation_secret,
    root_application,
    s3_client_secret,
    s3_identities_secret,
    services_of,
    sync_operation,
    trino_server_secret,
    trino_users_secret,
    unsynced_manual_apps,
    without_profile,
)

ROOT = Path(__file__).resolve().parents[1]
CHART = ROOT / "infra" / "argocd" / "apps"


def test_chain_puts_included_profiles_first() -> None:
    """agent depends on core, so core is applied before agent."""
    assert profile_chain("agent", {"core": [], "agent": ["core"]}) == ["core", "agent"]


def test_a_profile_builds_only_its_own_images() -> None:
    """`data` runs one of our services, `core` none."""
    values = CHART / "values.yaml"
    assert services_of(["core"], values) == []
    assert services_of(["core", "data"], values) == ["change_publisher"]
    assert set(services_of(["core", "agent"], values)) == {
        "action_mcp",
        "alert_bridge",
        "opsdata_mcp",
        "rag_mcp",
    }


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
    assert set(includes) == {"core", "agent", "data", "data-stream", "data-batch", "ml"}
    assert all(dep in includes for deps in includes.values() for dep in deps)
    assert profile_chain("agent", includes) == ["core", "agent"]
    assert profile_chain("data-stream", includes) == ["core", "data", "data-stream"]
    assert profile_chain("data-batch", includes) == ["core", "data", "data-batch"]


def test_a_profile_can_leave_out_components_of_the_ones_it_includes() -> None:
    """Batch jobs need no live shop; every name must be a real component of the chain."""
    path = ROOT / "infra" / "profiles.toml"
    includes, left_out = load_includes(path), load_without(path)
    assert left_out["data-batch"] == ["otel-demo"]
    assert left_out["core"] == left_out["data"] == left_out["data-stream"] == []
    values = yaml.safe_load((CHART / "values.yaml").read_text())["components"]
    for profile, names in left_out.items():
        below = profile_chain(profile, includes)[:-1]
        assert set(names) <= {c["name"] for dep in below for c in values[dep]}


def test_the_root_application_names_what_is_left_out() -> None:
    """The parameter is always there, so that turning the shop on again removes it."""
    params = root_application("core", "main", without=["otel-demo", "x"])
    found = {p["name"]: p["value"] for p in params["spec"]["source"]["helm"]["parameters"]}
    assert found["without"] == "otel-demo x"


def test_the_root_application_names_the_profiles_that_are_up() -> None:
    """A component of core can then have other settings while profile data is up."""
    root = root_application("core", "main", enabled=["core", "data"])
    params = {p["name"]: p["value"] for p in root["spec"]["source"]["helm"]["parameters"]}
    assert params["enabled"] == "core data"


def test_a_profile_that_goes_down_is_no_longer_named_to_the_others() -> None:
    """Only the list of profiles changes; revision and left out components stay."""
    root = root_application("core", "feat/x", without=["shop"], enabled=["core", "data"])
    [patched] = without_profile([root, root_application("ml", "main", enabled=["ml"])], "data")
    assert patched["metadata"]["name"] == "root-core"
    params = {p["name"]: p["value"] for p in patched["spec"]["source"]["helm"]["parameters"]}
    assert params == {
        "profile": "core",
        "revision": "feat/x",
        "repoURL": REPO_URL,
        "without": "shop",
        "enabled": "core",
    }


def test_a_root_from_the_cluster_has_no_empty_values() -> None:
    """Kubernetes leaves out `value` when it is empty."""
    root = root_application("core", "main", enabled=["core", "data"])
    parameters = root["spec"]["source"]["helm"]["parameters"]
    root["spec"]["source"]["helm"]["parameters"] = [
        {name: value for name, value in p.items() if value} for p in parameters
    ]
    [patched] = without_profile([root], "data")
    params = {p["name"]: p["value"] for p in patched["spec"]["source"]["helm"]["parameters"]}
    assert (params["without"], params["enabled"]) == ("", "core")


@pytest.mark.skipif(shutil.which("helm") is None, reason="helm not installed; chart not rendered")
@pytest.mark.parametrize(
    ("enabled", "files"),
    [
        ("core", ["otel-collector.yaml"]),
        ("core agent", ["otel-collector.yaml"]),
        ("core data", ["otel-collector.yaml", "otel-collector-kafka.yaml"]),
        ("core data data-batch", ["otel-collector.yaml", "otel-collector-kafka.yaml"]),
        ("core data-old", ["otel-collector.yaml"]),
    ],
)
def test_the_collector_writes_to_kafka_only_while_kafka_is_there(
    enabled: str, files: list[str]
) -> None:
    """Without profile data its settings are those of core, so nothing waits for a broker."""
    apps = {a["metadata"]["name"]: a for a in render_chart("core", enabled=enabled)}
    values = apps["otel-collector"]["spec"]["sources"][0]["helm"]["valueFiles"]
    assert values == [f"$values/observability/values/{name}" for name in files]


INCLUDES = {
    "core": [],
    "agent": ["core"],
    "data": ["core"],
    "data-stream": ["data"],
    "data-batch": ["data"],
}


@pytest.mark.parametrize(
    ("target", "enabled", "in_the_way"),
    [
        ("data", ["core"], []),
        ("data", ["core", "agent"], ["agent"]),
        ("data-batch", ["core", "data", "data-stream"], ["data-stream"]),
        ("data-stream", ["core", "data"], []),
        ("core", ["core", "agent"], []),
        ("agent", [], []),
        ("agent", ["core", "retired"], []),
    ],
)
def test_profiles_that_do_not_fit_together_are_found(
    target: str, enabled: list[str], in_the_way: list[str]
) -> None:
    """Two of them at once need more memory than the VM has."""
    assert conflicting(target, enabled, INCLUDES) == in_the_way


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
    expected = {"profile": "agent", "revision": "feat/x", "repoURL": REPO_URL}
    expected |= {"without": "", "enabled": ""}
    assert params == expected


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


def test_pending_waits_for_jobs_that_run_after_the_sync() -> None:
    """Synced + Healthy says nothing about a PostSync job, for example the lakehouse setup."""
    running, failed = app("a", "Synced", "Healthy"), app("b", "Synced", "Healthy")
    running["status"]["operationState"] = {"phase": "Running"}
    failed["status"]["operationState"] = {"phase": "Failed"}
    done = app("c", "Synced", "Healthy")
    done["status"]["operationState"] = {"phase": "Succeeded"}
    assert pending_apps([running, failed, done], "abc") == ["a: sync Running", "b: sync Failed"]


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


def render_chart(profile: str, without: str = "", enabled: str = "") -> list[dict[str, Any]]:
    """Render the apps chart for one profile and parse the manifests."""
    settings = ["--set", f"profile={profile}", "--set", f"without={without}"]
    settings += ["--set", f"enabled={enabled}"]
    out = subprocess.run(
        ["helm", "template", "root", str(CHART), *settings],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return [doc for doc in yaml.safe_load_all(out) if doc]


@pytest.mark.skipif(shutil.which("helm") is None, reason="helm not installed; chart not rendered")
@pytest.mark.parametrize("profile", ["core", "agent", "data", "data-stream", "data-batch", "ml"])
def test_chart_renders_well_formed_child_apps(profile: str) -> None:
    """Every child app is labeled, cascades on delete, uses the opspilot project and auto-syncs."""
    for app in render_chart(profile):
        assert app["kind"] == "Application"
        assert app["metadata"]["labels"]["opspilot.io/profile"] == profile
        assert "resources-finalizer.argocd.argoproj.io" in app["metadata"]["finalizers"]
        assert app["spec"]["project"] == "opspilot"
        if app["metadata"]["name"] != "otel-demo":
            assert app["spec"]["syncPolicy"]["automated"] == {"prune": True, "selfHeal": True}


@pytest.mark.skipif(shutil.which("helm") is None, reason="helm not installed; chart not rendered")
def test_only_the_named_components_are_left_out() -> None:
    """The names are compared as a whole."""
    everything = {a["metadata"]["name"] for a in render_chart("core")}
    fewer = {a["metadata"]["name"] for a in render_chart("core", "otel-demo loki")}
    assert everything - fewer == {"otel-demo", "loki"}
    assert {a["metadata"]["name"] for a in render_chart("core", "otel")} == everything


def all_components() -> list[dict[str, Any]]:
    """Every component from the chart values, across profiles."""
    values = yaml.safe_load((CHART / "values.yaml").read_text())
    return [c for components in values["components"].values() for c in components or []]


def test_component_files_exist_in_repo() -> None:
    """Repo paths and chart values files named by components are real."""
    for component in all_components():
        if "chart" in component:
            files = [component["valuesFile"], *component.get("valuesWith", {}).values()]
            assert all((ROOT / file).is_file() for file in files), component["name"]
        else:
            assert any((ROOT / component["path"]).glob("*.yaml")), component["name"]


def test_chart_components_are_pinned_and_allowlisted() -> None:
    """Upstream charts use an exact version recorded in versions.md and an allowed Helm repo."""
    project = yaml.safe_load((ROOT / "infra/argocd/install/appproject.yaml").read_text())
    versions = (ROOT / "versions.md").read_text()
    for component in (c for c in all_components() if "chart" in c):
        assert re.fullmatch(r"v?\d+\.\d+\.\d+", component["version"]), component["name"]
        assert component["version"] in versions, component["name"]
        assert not component["chartRepo"].startswith("oci://"), "ArgoCD wants OCI repos bare"
        assert component["chartRepo"] in project["spec"]["sourceRepos"], component["name"]


@pytest.mark.skipif(shutil.which("helm") is None, reason="helm not installed; chart not rendered")
def test_upstream_chart_component_uses_values_from_this_repo() -> None:
    """A chart component becomes a multi-source app: Helm chart + values at our revision."""
    apps = {a["metadata"]["name"]: a for a in render_chart("core")}
    chart, values = apps["kube-prometheus-stack"]["spec"]["sources"]
    assert chart["chart"] == "kube-prometheus-stack"
    assert chart["helm"]["valueFiles"] == [
        "$values/observability/values/kube-prometheus-stack.yaml"
    ]
    assert values["repoURL"] == REPO_URL
    assert values["targetRevision"] == "main"
    assert values["ref"] == "values"


def test_pending_accepts_multi_source_app_with_our_revision() -> None:
    """Multi-source apps report `revisions`; ours must be one of them."""
    multi = app("kps", "Synced", "Healthy")
    multi["status"]["sync"] = {"status": "Synced", "revisions": ["96.9.1", "abc"]}
    assert pending_apps([multi], "abc") == []
    assert pending_apps([multi], "new") == ["kps: Synced/Healthy (old revision)"]


def test_grafana_secret_carries_the_given_password() -> None:
    """The Secret has the keys the Grafana chart reads."""
    secret = grafana_admin_secret("s3cret")
    assert secret["metadata"] == {"name": "grafana-admin", "namespace": "observability"}
    assert secret["stringData"] == {"admin-user": "admin", "admin-password": "s3cret"}


@pytest.mark.skipif(shutil.which("helm") is None, reason="helm not installed; chart not rendered")
def test_only_the_shop_opts_out_of_auto_sync() -> None:
    """ArgoCD must never revert a fault by itself; `selfHeal: false` alone still syncs once."""
    policies = {a["metadata"]["name"]: a["spec"]["syncPolicy"] for a in render_chart("core")}
    assert [name for name, policy in policies.items() if "automated" not in policy] == ["otel-demo"]
    assert "ServerSideApply=true" in policies["otel-demo"]["syncOptions"]


@pytest.mark.skipif(shutil.which("helm") is None, reason="helm not installed; chart not rendered")
def test_chaos_mesh_ignores_certificates_generated_on_every_render() -> None:
    """The chart makes new certs per render; ArgoCD must neither report nor rotate them."""
    [chaos] = [a for a in render_chart("agent") if a["metadata"]["name"] == "chaos-mesh"]
    ignored = {d["kind"] for d in chaos["spec"]["ignoreDifferences"]}
    assert ignored == {
        "Secret",
        "MutatingWebhookConfiguration",
        "ValidatingWebhookConfiguration",
        "Deployment",
        "DaemonSet",
    }
    assert "RespectIgnoreDifferences=true" in chaos["spec"]["syncPolicy"]["syncOptions"]
    for app in render_chart("core"):
        assert "ignoreDifferences" not in app["spec"]
        assert "RespectIgnoreDifferences=true" not in app["spec"]["syncPolicy"]["syncOptions"]


def manual_app(sync: str, revision: str = "abc", **extra: Any) -> dict[str, Any]:
    """An app without automated sync, like the shop."""
    options = {"syncPolicy": {"syncOptions": ["ServerSideApply=true"]}}
    return {**app("otel-demo", sync, "Healthy", revision), "spec": options, **extra}


def test_make_up_syncs_a_manual_app_that_differs_from_git() -> None:
    """ArgoCD does not sync the shop by itself, so `make up` has to."""
    automated = {**app("loki", "OutOfSync", "Healthy"), "spec": {"syncPolicy": {"automated": {}}}}
    root = app("root-core", "OutOfSync", "Healthy")
    root["spec"] = {"syncPolicy": {"automated": {"prune": True}}}
    shop = manual_app("OutOfSync")
    assert unsynced_manual_apps([automated, root, shop], "abc") == [shop]


@pytest.mark.parametrize(
    "shop",
    [
        manual_app("Synced"),
        manual_app("Unknown"),
        manual_app("OutOfSync", revision="old"),
        manual_app("OutOfSync", operation={"sync": {}}),
    ],
    ids=["synced", "not compared yet", "old revision", "already syncing"],
)
def test_make_up_leaves_a_manual_app_alone(shop: dict[str, Any]) -> None:
    """Sync only once ArgoCD has compared the app with the commit being deployed."""
    assert unsynced_manual_apps([shop], "abc") == []


def test_manual_sync_uses_the_options_of_the_app() -> None:
    """An operation does not inherit syncOptions from the app's policy."""
    sync = sync_operation(manual_app("OutOfSync"))["operation"]["sync"]
    assert sync == {"prune": True, "syncOptions": ["ServerSideApply=true"]}


def test_every_gateway_client_gets_its_own_key() -> None:
    """The gateway tells clients apart by key, for rate limits and tool permissions."""
    data = gateway_clients_secret({})["stringData"]
    entries = {name: json.loads(value) for name, value in data.items()}
    assert set(entries) == set(GATEWAY_CLIENTS)
    assert "remediation-agent" in entries
    assert all(entry["metadata"] == {"client": name} for name, entry in entries.items())
    assert len({entry["key"] for entry in entries.values()}) == len(entries)
    assert min(len(entry["key"]) for entry in entries.values()) >= 24


def test_existing_gateway_keys_are_kept_and_unknown_ones_dropped() -> None:
    """Adding a client must not lock out the others; removing one revokes its key."""
    first = gateway_clients_secret({})["stringData"]
    kept = first["kagent"]
    second = gateway_clients_secret({"kagent": kept, "retired": "x"})["stringData"]
    assert second["kagent"] == kept
    assert set(second) == set(GATEWAY_CLIENTS)
    assert gateway_clients_secret(first)["stringData"] == first


def test_each_postgres_role_gets_its_own_password() -> None:
    """One database and role per component; existing passwords are kept."""
    first = postgres_roles_secret({})["stringData"]
    assert set(first) == {"postgres", *POSTGRES_ROLES}
    assert len(set(first.values())) == len(first)
    assert min(len(password) for password in first.values()) >= 24
    assert postgres_roles_secret(first)["stringData"] == first


def test_the_lakehouse_has_a_postgres_of_its_own() -> None:
    """Same form, other namespace and roles, so `make down` of one profile spares the other."""
    secret = postgres_roles_secret({}, "lakehouse", ("lakekeeper",))
    assert secret["metadata"]["namespace"] == "lakehouse"
    assert set(secret["stringData"]) == {"postgres", "lakekeeper"}


def test_each_s3_client_has_its_own_key_and_only_its_buckets() -> None:
    """Keys are kept, so running pods stay valid; grants always follow the code."""
    first = s3_identities_secret({})["stringData"]
    found = json.loads(first["seaweedfs_s3_config"])["identities"]
    assert [identity["name"] for identity in found] == list(S3_CLIENTS)
    keys = [key["secretKey"] for identity in found for key in identity["credentials"]]
    assert len(set(keys)) == len(S3_CLIENTS) and min(map(len, keys)) >= 32
    for identity in found:
        name = identity["name"]
        buckets = {action.partition(":")[2] for action in identity["actions"]}
        # "" would mean every bucket
        assert buckets == {*S3_CLIENTS[name], *S3_READERS.get(name, ())}
        changes = {a.partition(":")[2] for a in identity["actions"] if a.startswith("Write")}
        assert changes == set(S3_CLIENTS[name])
        assert not any(action.startswith("Admin") for action in identity["actions"])
    assert s3_identities_secret(first)["stringData"] == first


def test_an_s3_client_reads_its_own_key_only() -> None:
    """The names are those that every S3 library knows."""
    config = s3_identities_secret({})["stringData"]["seaweedfs_s3_config"]
    secret = s3_client_secret("trino", config)
    assert secret["metadata"] == {"name": "s3-trino", "namespace": "lakehouse"}
    [identity] = [i for i in json.loads(config)["identities"] if i["name"] == "trino"]
    [key] = identity["credentials"]
    assert secret["stringData"] == {
        "AWS_ACCESS_KEY_ID": key["accessKey"],
        "AWS_SECRET_ACCESS_KEY": key["secretKey"],
    }


def test_only_two_s3_keys_open_the_truth() -> None:
    """The key behind the catalog that agents query is not one of them."""
    grants = [*S3_CLIENTS.items(), *S3_READERS.items()]
    allowed = {name for name, buckets in grants if "truth" in buckets}
    assert allowed == {"lakekeeper", "trino-truth"}
    assert S3_CLIENTS["trino-truth"] == ("truth",)


def test_trino_knows_the_password_of_each_user_only_as_a_hash() -> None:
    """The form of Trino's password file: name:iterations:salt:hash."""
    first = trino_users_secret({})["stringData"]
    assert set(first) == {*TRINO_USERS, "password.db"} and set(TRINO_USERS) == {"admin", "agents"}
    lines = dict(line.split(":", 1) for line in first["password.db"].splitlines())
    for user in TRINO_USERS:
        assert len(first[user]) >= 24 and first[user] not in first["password.db"]
        iterations, salt, found = lines[user].split(":")
        key = hashlib.pbkdf2_hmac(
            "sha1", first[user].encode(), bytes.fromhex(salt), int(iterations), 64
        )
        assert key.hex() == found
    assert trino_users_secret(first)["stringData"] == first


def test_a_hash_that_does_not_fit_its_password_is_made_again() -> None:
    """For example after somebody changed the password in the Secret, or for a new user."""
    first = trino_users_secret({})["stringData"]
    changed = trino_users_secret({**first, "agents": "another"})["stringData"]
    before, after = (s["password.db"].splitlines() for s in (first, changed))
    assert before[0] == after[0] and before[1] != after[1]


@pytest.mark.skipif(shutil.which("openssl") is None, reason="openssl not installed")
def test_trino_gets_a_certificate_that_clients_can_check() -> None:
    """Made once; clients read `ca.crt`, the key stays with the server."""
    first = trino_server_secret({})["stringData"]
    assert set(first) == {"server.pem", "ca.crt", "shared-secret"}
    assert "PRIVATE KEY" in first["server.pem"] and "PRIVATE KEY" not in first["ca.crt"]
    assert first["ca.crt"] in first["server.pem"]
    names = ssl.create_default_context(cadata=first["ca.crt"]).get_ca_certs()[0]["subjectAltName"]
    assert {("DNS", "trino.lakehouse"), ("IP Address", "127.0.0.1")} <= set(names)
    assert trino_server_secret(first)["stringData"] == first


def test_the_key_that_encrypts_stored_credentials_never_changes() -> None:
    """With another one Lakekeeper could not read its own database."""
    first = lakekeeper_secret({})["stringData"]
    assert len(first["encryptionKey"]) >= 32
    assert lakekeeper_secret(first)["stringData"] == first


def test_kagent_gets_its_database_url_and_its_own_gateway_key() -> None:
    """Agent pods read the key only; the database URL stays with the controller."""
    database, model = kagent_secrets("pw", json.dumps({"key": "k1", "metadata": {}}))
    assert {s["metadata"]["namespace"] for s in (database, model)} == {"kagent"}
    url = "postgres://kagent:pw@postgres.postgres:5432/kagent?sslmode=disable"
    assert database["stringData"] == {"url": url}
    assert model["stringData"] == {"OPENAI_API_KEY": "k1", "authorization": "Bearer k1"}


def test_the_remediation_agent_calls_its_tools_with_its_own_key() -> None:
    """Only this key may apply a change (ADR 0006); no other agent refers to this Secret."""
    secret = remediation_secret(json.dumps({"key": "k2", "metadata": {}}))
    assert secret["metadata"] == {"name": "remediation-key", "namespace": "kagent"}
    assert secret["stringData"] == {"authorization": "Bearer k2"}


def test_alert_bridge_gets_its_own_gateway_key() -> None:
    """The only one that may start the commander."""
    secret = alert_bridge_secret(json.dumps({"key": "k3", "metadata": {}}))
    assert secret["metadata"] == {"name": "alert-bridge-key", "namespace": "opspilot"}
    assert secret["stringData"] == {"key": "k3"}


def test_action_mcp_gets_the_url_of_its_own_database() -> None:
    """One role and one database per component."""
    secret = database_secret("action-mcp-database", "opspilot", "action_mcp", "pw")
    assert secret["metadata"] == {"name": "action-mcp-database", "namespace": "opspilot"}
    url = "postgres://action_mcp:pw@postgres.postgres:5432/action_mcp?sslmode=disable"
    assert secret["stringData"] == {"url": url}


def test_the_gateway_reaches_the_model_through_the_tunnel_of_this_mac() -> None:
    """.env holds the address as this Mac sees it; for a pod, localhost is the pod."""
    secret, backend = model_objects("http://localhost:8001/v1/", "k1", "Qwen/Qwen3-8B-AWQ")
    assert secret["stringData"] == {"Authorization": "Bearer k1"}
    spec = backend["spec"]
    provider = spec["ai"]["provider"]
    assert (provider["host"], provider["port"]) == ("host.docker.internal", 8001)
    assert provider["custom"]["model"] == "Qwen/Qwen3-8B-AWQ"
    assert spec["policies"]["auth"]["secretRef"]["name"] == secret["metadata"]["name"]
    assert "tls" not in spec["policies"]
    assert "k1" not in json.dumps(backend)


def test_a_model_elsewhere_is_reached_with_tls() -> None:
    """The EKS day uses a public name (llm/tunnel.md)."""
    _, backend = model_objects("https://llm.example.com/v1", "k1", "m")
    provider = backend["spec"]["ai"]["provider"]
    assert (provider["host"], provider["port"]) == ("llm.example.com", 443)
    assert backend["spec"]["policies"]["tls"] == {}


def test_without_an_endpoint_the_stub_answers() -> None:
    """The platform also runs without a GPU. The stub gets no key."""
    [backend] = model_objects("", "k1", "m")
    provider = backend["spec"]["ai"]["provider"]
    assert provider["custom"]["backendRef"] == {"name": "stub-llm", "port": 8000}
    assert "policies" not in backend["spec"]


@pytest.mark.parametrize(
    ("url", "key"),
    [("http://localhost:8001", "k"), ("localhost:8001/v1", "k"), ("http://h/v1", "")],
)
def test_an_unusable_model_address_stops_make_up(url: str, key: str) -> None:
    """Better than a gateway that answers 500 later."""
    with pytest.raises(ValueError, match="LLM_"):
        model_objects(url, key, "m")
