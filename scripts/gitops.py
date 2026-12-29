"""`make up/down PROFILE=...`: turn profiles on and off through ArgoCD root Applications."""

import argparse
import base64
import hashlib
import json
import os
import secrets
import subprocess
import sys
import tempfile
import time
import tomllib
from collections.abc import Callable, Mapping, Sequence
from functools import partial
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import yaml

from llm.client import Settings

ROOT = Path(__file__).resolve().parents[1]
REPO_URL = "https://github.com/DoNotChoke/OpsPilot.git"
NAMESPACE = "argocd"
FINALIZER = "resources-finalizer.argocd.argoproj.io"
# One gateway key per client; remediation-agent alone may call the apply tool.
GATEWAY_CLIENTS = ("kagent", "remediation-agent", "alert-bridge", "evals", "test")
# One database and role each in the shared Postgres (infra/k8s/postgres).
POSTGRES_ROLES = ("kagent", "rag_mcp", "action_mcp", "alert_bridge")
# The lakehouse has a Postgres of its own, and one S3 key per client with the buckets it may use.
LAKEHOUSE = "lakehouse"
LAKEHOUSE_ROLES = ("lakekeeper",)
# Agents will query with the key `trino`, so that one must never open the truth.
S3_CLIENTS = {
    "lakekeeper": ("lake", "truth"),
    "trino": ("lake",),
    "trino-truth": ("truth",),
    "spark": ("lake",),
    "generator": ("landing",),
    "flink": ("lake", "flink"),
}
S3_READERS = {"spark": ("landing",)}  # these it may read but not change
TRINO_USERS = ("admin", "agents")  # what each may do: infra/values/trino.yaml
ARGOCD_CRDS = ["crd/applications.argoproj.io", "crd/appprojects.argoproj.io"]

App = Mapping[str, Any]


def load_includes(path: Path) -> dict[str, list[str]]:
    """Read each profile's `includes` list from profiles.toml (missing means none)."""
    profiles = tomllib.loads(path.read_text())["profiles"]
    return {name: list(p.get("includes", [])) for name, p in profiles.items()}


def load_without(path: Path) -> dict[str, list[str]]:
    """Read which components of its included profiles each profile leaves out."""
    profiles = tomllib.loads(path.read_text())["profiles"]
    return {name: list(p.get("without", [])) for name, p in profiles.items()}


def services_of(profiles: Sequence[str], values: Path) -> list[str]:
    """Folders in services/ that these profiles deploy, so their images must exist."""
    components = yaml.safe_load(values.read_text())["components"]
    paths = [Path(c.get("path", "")) for name in profiles for c in components.get(name) or []]
    return [path.parts[1] for path in paths if path.parts[:1] == ("services",)]


def conflicting(
    target: str, enabled: Sequence[str], includes: Mapping[str, Sequence[str]]
) -> list[str]:
    """Enabled profiles that neither belong to the target nor contain it: too much memory."""
    chain = profile_chain(target, includes)
    others = [name for name in enabled if name in includes and name not in chain]
    return [name for name in others if target not in profile_chain(name, includes)]


def profile_chain(profile: str, includes: Mapping[str, Sequence[str]]) -> list[str]:
    """Return the profile and everything it includes, dependencies first."""
    order: list[str] = []
    visiting: list[str] = []

    def visit(name: str) -> None:
        """Depth-first walk that appends a profile after its includes."""
        if name not in includes:
            raise ValueError(f"unknown profile: {name} (available: {', '.join(includes)})")
        if name in visiting:
            raise ValueError(f"include cycle: {' -> '.join([*visiting, name])}")
        if name in order:
            return
        visiting.append(name)
        for dep in includes[name]:
            visit(dep)
        visiting.pop()
        order.append(name)

    visit(profile)
    return order


def root_application(
    profile: str,
    revision: str,
    repo_url: str = REPO_URL,
    without: Sequence[str] = (),
    enabled: Sequence[str] = (),
) -> dict[str, Any]:
    """Build the root Application that renders a profile's child apps from infra/argocd/apps."""
    params = {"profile": profile, "revision": revision, "repoURL": repo_url}
    params |= {"without": " ".join(without), "enabled": " ".join(enabled)}
    return {
        "apiVersion": "argoproj.io/v1alpha1",
        "kind": "Application",
        "metadata": {
            "name": f"root-{profile}",
            "namespace": NAMESPACE,
            "labels": {"opspilot.io/root": "true", "opspilot.io/profile": profile},
            "finalizers": [FINALIZER],
        },
        "spec": {
            "project": "opspilot",
            "source": {
                "repoURL": repo_url,
                "targetRevision": revision,
                "path": "infra/argocd/apps",
                "helm": {"parameters": [{"name": k, "value": v} for k, v in params.items()]},
            },
            "destination": {"server": "https://kubernetes.default.svc", "namespace": NAMESPACE},
            "syncPolicy": {"automated": {"prune": True, "selfHeal": True}},
        },
    }


def without_profile(roots: Sequence[App], profile: str) -> list[App]:
    """The root applications that name a profile as enabled, changed so that they do not."""
    changed = []
    for root in roots:
        parameters = root["spec"]["source"]["helm"]["parameters"]
        found = {p["name"]: p.get("value", "") for p in parameters}
        enabled = found.get("enabled", "").split()
        if profile not in enabled or found["profile"] == profile:
            continue
        found["enabled"] = " ".join(name for name in enabled if name != profile)
        copy = json.loads(json.dumps(root))
        copy["spec"]["source"]["helm"]["parameters"] = [
            {"name": name, "value": value} for name, value in found.items()
        ]
        changed.append(copy)
    return changed


def branch_push_problem(branch: str, local_sha: str, remote_sha: str | None) -> str | None:
    """Explain why ArgoCD would not deploy the working copy's commit, or None if it would."""
    if branch == "HEAD":
        return "detached HEAD: check out a branch that exists on origin"
    if remote_sha is None:
        return f"branch {branch} is not on origin; run: git push -u origin {branch}"
    if remote_sha != local_sha:
        return f"branch {branch} has unpushed commits (or is behind origin); run: git push"
    return None


def pending_apps(apps: Sequence[App], revision_sha: str | None) -> list[str]:
    """List apps not Synced + Healthy (at `revision_sha`) and declared children not created."""
    pending = []
    names = {app["metadata"]["name"] for app in apps}
    for app in apps:
        for res in app.get("status", {}).get("resources", []):
            if res.get("kind") == "Application" and res["name"] not in names:
                pending.append(f"{res['name']}: not created")
        status = app.get("status", {})
        phase = status.get("operationState", {}).get("phase", "Succeeded")
        sync = status.get("sync", {}).get("status", "Unknown")
        health = status.get("health", {}).get("status", "Unknown")
        deployed = status.get("sync", {})
        revisions = deployed.get("revisions") or [deployed.get("revision")]
        stale = revision_sha is not None and revision_sha not in revisions
        if sync != "Synced" or health != "Healthy" or stale:
            note = " (old revision)" if stale and sync == "Synced" else ""
            pending.append(f"{app['metadata']['name']}: {sync}/{health}{note}")
        elif phase != "Succeeded":  # a job after the sync still runs, or failed
            pending.append(f"{app['metadata']['name']}: sync {phase}")
    return pending


def unsynced_manual_apps(apps: Sequence[App], revision_sha: str | None) -> list[App]:
    """Apps without automated sync that differ from git and are not being synced already."""
    found = []
    for app in apps:
        sync = app.get("status", {}).get("sync", {})
        revisions = sync.get("revisions") or [sync.get("revision")]
        current = revision_sha is None or revision_sha in revisions
        manual = "automated" not in app["spec"].get("syncPolicy", {})
        if manual and current and sync.get("status") == "OutOfSync" and "operation" not in app:
            found.append(app)
    return found


def sync_operation(app: App) -> dict[str, Any]:
    """Patch that makes ArgoCD sync an app once."""
    options = app["spec"]["syncPolicy"]["syncOptions"]
    return {"operation": {"sync": {"prune": True, "syncOptions": options}}}


def grafana_admin_secret(password: str) -> dict[str, Any]:
    """Build the Grafana admin Secret referenced by the kube-prometheus-stack values."""
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": "grafana-admin", "namespace": "observability"},
        "stringData": {"admin-user": "admin", "admin-password": password},
    }


def gateway_clients_secret(existing: Mapping[str, str]) -> dict[str, Any]:
    """Build the Secret with the gateway's client keys, keeping the keys that exist."""

    def entry(client: str) -> str:
        """A new key; the metadata names the client in limits, rules and traces."""
        return json.dumps({"key": secrets.token_urlsafe(24), "metadata": {"client": client}})

    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": "gateway-clients", "namespace": "agentgateway"},
        "stringData": {name: existing.get(name) or entry(name) for name in GATEWAY_CLIENTS},
    }


def postgres_roles_secret(
    existing: Mapping[str, str], namespace: str = "postgres", roles: Sequence[str] = POSTGRES_ROLES
) -> dict[str, Any]:
    """Build the Secret with a password per Postgres role, keeping the ones that exist."""
    roles = ("postgres", *roles)
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": "postgres-roles", "namespace": namespace},
        "stringData": {role: existing.get(role) or secrets.token_urlsafe(24) for role in roles},
    }


def s3_identities_secret(existing: Mapping[str, str]) -> dict[str, Any]:
    """Build SeaweedFS's list of clients: keys that exist are kept, grants follow the code."""
    before = json.loads(existing.get("seaweedfs_s3_config", '{"identities": []}'))["identities"]
    known = {identity["name"]: identity["credentials"] for identity in before}

    def identity(name: str, buckets: Sequence[str]) -> dict[str, Any]:
        """One client; an action without a bucket would hold for all of them."""
        reads = [f"{act}:{b}" for b in S3_READERS.get(name, ()) for act in ("Read", "List")]
        new = [{"accessKey": secrets.token_hex(10), "secretKey": secrets.token_urlsafe(30)}]
        actions = [f"{act}:{b}" for b in buckets for act in ("Read", "Write", "List", "Tagging")]
        return {"name": name, "credentials": known.get(name) or new, "actions": actions + reads}

    config = {"identities": [identity(name, buckets) for name, buckets in S3_CLIENTS.items()]}
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": "s3-identities", "namespace": LAKEHOUSE},
        "stringData": {"seaweedfs_s3_config": json.dumps(config)},
    }


def s3_client_secret(
    name: str, config: str, existing: Mapping[str, str] | None = None
) -> dict[str, Any]:
    """Build the Secret with the S3 key of one client; `config` decides, not what exists."""
    [key] = next(i["credentials"] for i in json.loads(config)["identities"] if i["name"] == name)
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": f"s3-{name}", "namespace": LAKEHOUSE},
        "stringData": {
            "AWS_ACCESS_KEY_ID": key["accessKey"],
            "AWS_SECRET_ACCESS_KEY": key["secretKey"],
        },
    }


def lakekeeper_secret(existing: Mapping[str, str]) -> dict[str, Any]:
    """Build the key that Lakekeeper encrypts the stored S3 key with; it must never change."""
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": "lakekeeper-encryption", "namespace": LAKEHOUSE},
        "stringData": {"encryptionKey": existing.get("encryptionKey") or secrets.token_urlsafe(32)},
    }


def _password_line(user: str, password: str, salt: bytes) -> str:
    """A line of Trino's password file: PBKDF2 with SHA-1, the only variant of it Trino reads."""
    rounds = 10_000
    key = hashlib.pbkdf2_hmac("sha1", password.encode(), salt, rounds, 64)
    return f"{user}:{rounds}:{salt.hex()}:{key.hex()}"


def trino_users_secret(existing: Mapping[str, str]) -> dict[str, Any]:
    """Build the passwords of Trino's users, and the file with their hashes that it reads."""
    passwords = {user: existing.get(user) or secrets.token_urlsafe(24) for user in TRINO_USERS}
    before = [line.split(":") for line in existing.get("password.db", "").splitlines()]
    salts = {parts[0]: bytes.fromhex(parts[2]) for parts in before}
    lines = [
        _password_line(user, password, salts.get(user) or secrets.token_bytes(16))
        for user, password in passwords.items()
    ]
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": "trino-users", "namespace": LAKEHOUSE},
        "stringData": {**passwords, "password.db": "\n".join(lines) + "\n"},
    }


def _certificate() -> tuple[str, str]:
    """A new private key and a certificate that Trino signs itself, valid for ten years."""
    names = ["DNS:trino", "DNS:trino.lakehouse", "DNS:trino.lakehouse.svc.cluster.local"]
    names += ["DNS:localhost", "IP:127.0.0.1"]  # port-forward
    config = f"""[req]
distinguished_name = name
x509_extensions = extensions
prompt = no
[name]
CN = trino
[extensions]
basicConstraints = critical, CA:TRUE
subjectAltName = {", ".join(names)}
"""
    with tempfile.TemporaryDirectory() as folder:
        key, cert, settings = (Path(folder) / name for name in ("key", "cert", "settings"))
        settings.write_text(config)
        command = ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-sha256"]
        command += ["-days", "3650", "-config", str(settings)]
        _run([*command, "-keyout", str(key), "-out", str(cert)], quiet=True)
        return key.read_text(), cert.read_text()


def trino_server_secret(existing: Mapping[str, str]) -> dict[str, Any]:
    """Build Trino's certificate, and the word its nodes know each other by; made once."""
    entries = dict(existing)
    if not entries:
        key, cert = _certificate()
        entries = {"server.pem": key + cert, "ca.crt": cert}
        entries["shared-secret"] = secrets.token_urlsafe(48)
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": "trino-server", "namespace": LAKEHOUSE},
        "stringData": entries,
    }


def database_secret(name: str, namespace: str, role: str, password: str) -> dict[str, Any]:
    """Build a Secret with the URL of a role's database in the shared Postgres."""
    url = f"postgres://{role}:{password}@postgres.postgres:5432/{role}?sslmode=disable"
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": name, "namespace": namespace},
        "stringData": {"url": url},
    }


def kagent_secrets(password: str, gateway_client: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """Build kagent's two Secrets: its database URL and its gateway key."""
    key = json.loads(gateway_client)["key"]
    model = {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": "kagent-model", "namespace": "kagent"},
        # for models and for tools
        "stringData": {"OPENAI_API_KEY": key, "authorization": f"Bearer {key}"},
    }
    return database_secret("kagent-database", "kagent", "kagent", password), model


def model_objects(base_url: str, api_key: str, model: str) -> list[dict[str, Any]]:
    """Build the gateway's way to the model: a Secret and a backend, or only the stub."""
    custom: dict[str, Any] = {"formats": [{"type": "Completions"}]}
    provider: dict[str, Any] = {"custom": custom}
    spec: dict[str, Any] = {"ai": {"provider": provider}}
    backend = {
        "apiVersion": "agentgateway.dev/v1alpha1",
        "kind": "AgentgatewayBackend",
        "metadata": {"name": "model", "namespace": "agentgateway"},
        "spec": spec,
    }
    if not base_url:
        custom["backendRef"] = {"name": "stub-llm", "port": 8000}
        return [backend]
    url = urlsplit(base_url)
    if url.scheme not in ("http", "https") or not url.hostname or url.path.rstrip("/") != "/v1":
        raise ValueError("LLM_BASE_URL must look like http://localhost:8001/v1")
    if not api_key:
        raise ValueError("LLM_API_KEY is not set")
    # Inside a pod, localhost is the pod itself; this name is the Mac with the tunnel.
    local = url.hostname in ("localhost", "127.0.0.1")
    provider["host"] = "host.docker.internal" if local else url.hostname
    provider["port"] = url.port or (443 if url.scheme == "https" else 80)
    custom["model"] = model
    spec["policies"] = {
        "auth": {"secretRef": {"name": "model-key"}},
        "http": {"requestTimeout": "5m"},  # long answers of a busy model
    }
    if url.scheme == "https":
        spec["policies"]["tls"] = {}
    secret = {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": "model-key", "namespace": "agentgateway"},
        "stringData": {"Authorization": f"Bearer {api_key}"},
    }
    return [secret, backend]


def _run(cmd: Sequence[str], stdin: str | None = None, quiet: bool = False) -> str:
    """Run a command, echoing it unless quiet, and return stdout; raises on failure."""
    if not quiet:
        print(f"$ {' '.join(cmd)}", flush=True)
    result = subprocess.run(cmd, input=stdin, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise subprocess.CalledProcessError(result.returncode, cmd, result.stdout, result.stderr)
    if not quiet and result.stdout.strip():
        print(result.stdout.rstrip(), flush=True)
    return result.stdout


def _git_revision() -> tuple[str, str | None, str]:
    """Return (branch, origin sha or None, local sha) for the working copy."""
    branch = _run(["git", "rev-parse", "--abbrev-ref", "HEAD"], quiet=True).strip()
    local = _run(["git", "rev-parse", "HEAD"], quiet=True).strip()
    remote_out = _run(["git", "ls-remote", "origin", f"refs/heads/{branch}"], quiet=True)
    remote = remote_out.split()[0] if remote_out.strip() else None
    return branch, remote, local


def _install_argocd(kubectl: list[str]) -> None:
    """Apply ArgoCD core + the opspilot AppProject, retrying once the CRDs are established."""
    apply = [*kubectl, "apply", "-k", str(ROOT / "infra/argocd/install"), "--server-side"]
    apply.append("--force-conflicts")
    try:
        _run(apply)
    except subprocess.CalledProcessError as err:
        if "no matches for kind" not in err.stderr:
            raise
        print("ArgoCD CRDs not ready yet; waiting and applying again", flush=True)
        _run([*kubectl, "wait", "--for=condition=Established", *ARGOCD_CRDS, "--timeout=60s"])
        _run(apply)
    ns = [*kubectl, "-n", NAMESPACE]
    _run([*ns, "wait", "--for=condition=Available", "deploy", "--all", "--timeout=180s"])
    _run([*ns, "rollout", "status", "statefulset/argocd-application-controller", "--timeout=180s"])


def _ensure_grafana_secret(kubectl: list[str]) -> None:
    """Create the Grafana admin Secret with a random password unless it already exists."""
    ns = "observability"
    get = [*kubectl, "-n", ns, "get", "secret", "grafana-admin", "--ignore-not-found", "-o", "name"]
    if _run(get, quiet=True).strip():
        return
    namespace = {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": ns}}
    for manifest in (namespace, grafana_admin_secret(secrets.token_urlsafe(18))):
        _run([*kubectl, "apply", "-f", "-"], stdin=json.dumps(manifest))


def remediation_secret(gateway_client: str) -> dict[str, Any]:
    """Build the Secret with the only gateway key that may apply a change (ADR 0006)."""
    key = json.loads(gateway_client)["key"]
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": "remediation-key", "namespace": "kagent"},
        "stringData": {"authorization": f"Bearer {key}"},
    }


def alert_bridge_secret(gateway_client: str) -> dict[str, Any]:
    """Build the Secret with the gateway key that may start the commander."""
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": "alert-bridge-key", "namespace": "opspilot"},
        "stringData": {"key": json.loads(gateway_client)["key"]},
    }


def _secret_entries(kubectl: list[str], namespace: str, name: str) -> dict[str, str]:
    """Entries of a Secret, none if it does not exist."""
    get = [*kubectl, "-n", namespace, "get", "secret", name, "--ignore-not-found", "-o", "json"]
    found = _run(get, quiet=True).strip()
    data = json.loads(found)["data"] if found else {}
    return {key: base64.b64decode(value).decode() for key, value in data.items()}


def _replace_secret(
    kubectl: list[str], build: Callable[[Mapping[str, str]], dict[str, Any]]
) -> dict[str, str]:
    """Create or update a Secret built from its current entries; return the new entries."""
    meta = build({})["metadata"]
    ns = meta["namespace"]
    existing = _secret_entries(kubectl, ns, meta["name"])
    secret = build(existing)
    entries: dict[str, str] = secret["stringData"]
    if entries == existing:
        return entries
    namespace = {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": ns}}
    _run([*kubectl, "apply", "-f", "-"], stdin=json.dumps(namespace))
    if existing:  # delete first, so that removed entries disappear
        _run([*kubectl, "-n", ns, "delete", "secret", meta["name"]])
    _run([*kubectl, "create", "-f", "-"], stdin=json.dumps(secret))
    return entries


def _ensure_agent_secrets(kubectl: list[str]) -> None:
    """Create or complete the Secrets of the gateway, Postgres and their users."""
    clients = _replace_secret(kubectl, gateway_clients_secret)
    roles = _replace_secret(kubectl, postgres_roles_secret)
    database, model = kagent_secrets(roles["kagent"], clients["kagent"])
    _replace_secret(kubectl, lambda _: database)
    _replace_secret(kubectl, lambda _: model)
    remediation = remediation_secret(clients["remediation-agent"])
    _replace_secret(kubectl, lambda _: remediation)
    action = database_secret("action-mcp-database", "opspilot", "action_mcp", roles["action_mcp"])
    _replace_secret(kubectl, lambda _: action)
    rag = database_secret("rag-mcp-database", "opspilot", "rag_mcp", roles["rag_mcp"])
    _replace_secret(kubectl, lambda _: rag)
    role = roles["alert_bridge"]
    bridge = database_secret("alert-bridge-database", "opspilot", "alert_bridge", role)
    _replace_secret(kubectl, lambda _: bridge)
    bridge_key = alert_bridge_secret(clients["alert-bridge"])
    _replace_secret(kubectl, lambda _: bridge_key)


def _ensure_lakehouse_secrets(kubectl: list[str]) -> None:
    """Create or complete the Secrets of the lakehouse: Postgres, Lakekeeper, Trino, S3 clients."""
    _replace_secret(kubectl, lambda old: postgres_roles_secret(old, LAKEHOUSE, LAKEHOUSE_ROLES))
    for build in (lakekeeper_secret, trino_users_secret, trino_server_secret):
        _replace_secret(kubectl, build)
    before = _secret_entries(kubectl, LAKEHOUSE, "s3-identities")
    after = _replace_secret(kubectl, s3_identities_secret)
    for name in S3_CLIENTS:
        _replace_secret(kubectl, partial(s3_client_secret, name, after["seaweedfs_s3_config"]))
    if before and before != after:  # SeaweedFS reads its clients only when it starts
        name = "deployment.apps/seaweedfs-all-in-one"
        ns = [*kubectl, "-n", LAKEHOUSE]
        if _run([*ns, "get", name, "--ignore-not-found", "-o", "name"], quiet=True).strip():
            _run([*ns, "rollout", "restart", name])


def _connect_model(kubectl: list[str], settings: Settings) -> None:
    """Point the gateway at the model of .env, once ArgoCD has installed the gateway's CRDs."""
    objects = model_objects(settings.base_url, settings.api_key.get_secret_value(), settings.model)
    for condition in ("create", "condition=Established"):
        crd = "crd/agentgatewaybackends.agentgateway.dev"
        _run([*kubectl, "wait", f"--for={condition}", crd, "--timeout=300s"], quiet=True)
    for manifest in objects:
        _run([*kubectl, "apply", "-f", "-"], stdin=json.dumps(manifest))
    if settings.base_url:
        print(f"model: {settings.model} at {settings.base_url}", flush=True)
    else:
        print("WARNING: LLM_BASE_URL is not set, /v1 of the gateway answers from the STUB model")


def _wait_healthy(kubectl: list[str], chain: Sequence[str], sha: str | None, timeout: int) -> bool:
    """Sync manual apps and poll until all are Synced + Healthy or the timeout passes."""
    selector = f"opspilot.io/profile in ({','.join(chain)})"
    get = [*kubectl, "-n", NAMESPACE, "get", "applications", "-l", selector, "-o", "json"]
    deadline = time.monotonic() + timeout
    last: list[str] | None = None
    synced: set[str] = set()
    while True:
        apps = json.loads(_run(get, quiet=True))["items"]
        for app in unsynced_manual_apps(apps, sha):
            name = app["metadata"]["name"]
            if name not in synced:  # once is enough; a failed sync ends in the timeout
                patch = ["patch", "application", name, "--type=merge", "-p"]
                _run([*kubectl, "-n", NAMESPACE, *patch, json.dumps(sync_operation(app))])
                synced.add(name)
        roots = {a["metadata"]["name"] for a in apps if a["metadata"]["name"].startswith("root-")}
        missing = [f"root-{p}: not created" for p in chain if f"root-{p}" not in roots]
        pending = missing + pending_apps(apps, sha)
        if not pending:
            names = ", ".join(sorted(a["metadata"]["name"] for a in apps))
            print(f"All {len(apps)} applications Synced/Healthy: {names}", flush=True)
            return True
        if pending != last:
            print("waiting for: " + "; ".join(pending), flush=True)
            last = pending
        if time.monotonic() > deadline:
            print(f"timed out after {timeout}s; still pending: {'; '.join(pending)}")
            return False
        time.sleep(5)


def _roots(kubectl: list[str]) -> list[App]:
    """The root Applications that exist; none before ArgoCD is installed."""
    crd = [*kubectl, "get", "crd", "applications.argoproj.io", "--ignore-not-found", "-o", "name"]
    if not _run(crd, quiet=True).strip():
        return []
    get = [*kubectl, "-n", NAMESPACE, "get", "applications", "-l", "opspilot.io/root=true"]
    roots: list[App] = json.loads(_run([*get, "-o", "json"], quiet=True))["items"]
    return roots


def _enabled(kubectl: list[str]) -> list[str]:
    """Profiles whose root Application exists."""
    return [root["metadata"]["labels"]["opspilot.io/profile"] for root in _roots(kubectl)]


def up(
    kubectl: list[str],
    chain: Sequence[str],
    without: Sequence[str],
    revision: str,
    sha: str | None,
    timeout: int,
) -> int:
    """Install ArgoCD, apply the chain's root apps, refresh them and wait until healthy."""
    _install_argocd(kubectl)
    if "core" in chain:
        _ensure_grafana_secret(kubectl)
    if "agent" in chain:
        _ensure_agent_secrets(kubectl)
    if "data" in chain:
        _ensure_lakehouse_secrets(kubectl)
    services = services_of(chain, ROOT / "infra/argocd/apps/values.yaml")
    if services := services + ["flink"] * ("data-stream" in chain):
        _run([sys.executable, str(ROOT / "scripts/build.py"), "--missing", *services])
    others = [name for name in _enabled(kubectl) if name not in chain]
    enabled = [*chain, *sorted(others)]
    for profile in chain:
        manifest = json.dumps(root_application(profile, revision, without=without, enabled=enabled))
        _run([*kubectl, "apply", "-f", "-"], stdin=manifest)
        selector = f"opspilot.io/profile={profile}"
        refresh = "argocd.argoproj.io/refresh=normal"
        _run(
            [
                *kubectl,
                "-n",
                NAMESPACE,
                "annotate",
                "applications",
                "-l",
                selector,
                refresh,
                "--overwrite",
            ]
        )
    if "agent" in chain:
        _connect_model(kubectl, Settings())
    return 0 if _wait_healthy(kubectl, chain, sha, timeout) else 1


def down(kubectl: list[str], profile: str, timeout: int) -> int:
    """Delete the profile's root app and wait for its child apps (and their resources) to go.

    First the others learn that it is gone, so that nothing keeps sending to it.
    """
    ns = [*kubectl, "-n", NAMESPACE]
    for root in without_profile(_roots(kubectl), profile):
        change = {"spec": {"source": {"helm": root["spec"]["source"]["helm"]}}}
        patch = ["--type=merge", "-p", json.dumps(change)]
        _run([*ns, "patch", "application", root["metadata"]["name"], *patch])
    wait = f"--timeout={timeout}s"
    _run([*ns, "delete", "application", f"root-{profile}", "--ignore-not-found", "--wait", wait])
    selector = f"opspilot.io/profile={profile}"
    _run([*ns, "wait", "--for=delete", "applications", "-l", selector, wait])
    print(f"profile {profile} is down (profiles it includes stay up)")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """Parse `up|down PROFILE`; exit 0 on success, 1 on any error."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["up", "down"])
    parser.add_argument("profile")
    parser.add_argument("--context", default="kind-opspilot")
    parser.add_argument("--profiles", type=Path, default=ROOT / "infra" / "profiles.toml")
    parser.add_argument("--revision", help="git revision to deploy (default: current branch)")
    parser.add_argument("--timeout", type=int, default=1200, help="seconds to wait for health")
    args = parser.parse_args(argv)

    try:
        includes = load_includes(args.profiles)
        chain = profile_chain(args.profile, includes)
        current = _run(["kubectl", "config", "current-context"], quiet=True).strip()
        if current != args.context:
            print(f"current kube context is {current}, expected {args.context}; stopping")
            return 1
        kubectl = ["kubectl", "--context", args.context]
        if args.action == "down":
            return down(kubectl, args.profile, args.timeout)

        if others := conflicting(args.profile, _enabled(kubectl), includes):
            commands = "; ".join(f"make down PROFILE={name}" for name in others)
            print(f"{args.profile} does not fit next to {', '.join(others)}; first: {commands}")
            return 1

        sha: str | None = None
        revision = args.revision
        if revision is None:
            revision, sha, local = _git_revision()
            problem = branch_push_problem(revision, local, sha)
            if problem and os.environ.get("ALLOW_UNPUSHED") != "1":
                print(f"{problem}\n(ArgoCD deploys from origin; ALLOW_UNPUSHED=1 to skip)")
                return 1
            if problem:
                print(f"warning: {problem}; deploying origin/{revision} anyway")
        print(f"profile {args.profile}: applying {', '.join(chain)} at {revision}", flush=True)
        without = load_without(args.profiles)[args.profile]
        return up(kubectl, chain, without, revision, sha, args.timeout)
    except ValueError as err:
        print(err, file=sys.stderr)
        return 1
    except subprocess.CalledProcessError as err:
        print(f"command failed: {' '.join(err.cmd)}\n{err.stderr.strip()}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
