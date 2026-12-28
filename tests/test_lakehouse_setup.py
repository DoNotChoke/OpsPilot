"""The lakehouse without a cluster: its setup job, its network rules and its settings."""

import importlib.util
import json
import re
import shutil
import subprocess
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
FOLDER = ROOT / "infra/k8s/lakehouse"
ENV = {"S3_ENDPOINT_URL": "http://s3", "AWS_ACCESS_KEY_ID": "id", "AWS_SECRET_ACCESS_KEY": "key"}


@pytest.fixture
def setup() -> ModuleType:
    """The script of the setup job; it lies next to its manifest, outside every package."""
    spec = importlib.util.spec_from_file_location("lakehouse_setup", FOLDER / "setup.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def trino() -> dict[str, Any]:
    """Settings of Trino's chart."""
    values: dict[str, Any] = yaml.safe_load((ROOT / "infra/values/trino.yaml").read_text())
    return values


class Lakekeeper:
    """Answers like the real one and keeps what was sent."""

    def __init__(self, bootstrapped: bool = False, warehouses: tuple[str, ...] = ()) -> None:
        """A server in some state."""
        self.bootstrapped, self.warehouses = bootstrapped, warehouses
        self.sent: list[tuple[str, Any]] = []

    def __call__(self, method: str, path: str, body: Any) -> Any:
        """One call to the management API."""
        if method == "GET":
            found = [{"name": name, "warehouse-id": f"id-{name}"} for name in self.warehouses]
            info = {"bootstrapped": self.bootstrapped}
            return info if path.endswith("/info") else {"warehouses": found}
        self.sent.append((path, body))
        return None


def test_a_new_server_is_initialised_and_gets_its_warehouse(setup: ModuleType) -> None:
    """In this order: before the bootstrap it accepts nothing else."""
    server = Lakekeeper()
    assert setup.prepare(server, "lake", setup.storage("lake", ENV)) == "created"
    [(first, _), (second, body)] = server.sent
    assert (first, second) == ("/management/v1/bootstrap", "/management/v1/warehouse")
    assert body["warehouse-name"] == "lake"
    assert body["storage-credential"]["aws-secret-access-key"] == "key"


def test_the_truth_lies_in_a_bucket_of_its_own(setup: ModuleType) -> None:
    """A warehouse per bucket, so that an S3 key opens one of them and not the other."""
    server = Lakekeeper(bootstrapped=True, warehouses=("lake",))
    assert setup.WAREHOUSES == ("lake", "truth")
    assert setup.prepare(server, "truth", setup.storage("truth", ENV)) == "created"
    [(_, body)] = server.sent
    assert body["warehouse-name"] == body["storage-profile"]["bucket"] == "truth"


def test_every_warehouse_has_a_bucket(setup: ModuleType) -> None:
    """Named twice in the settings, because ArgoCD would not see a new bucket otherwise."""
    seaweedfs = yaml.safe_load((ROOT / "infra/values/seaweedfs.yaml").read_text())["allInOne"]
    buckets = [bucket["name"] for bucket in seaweedfs["s3"]["createBuckets"]]
    assert set(setup.WAREHOUSES) <= set(buckets)
    assert seaweedfs["annotations"]["opspilot.io/buckets"].split() == buckets


def test_repeating_the_setup_only_renews_the_key(setup: ModuleType) -> None:
    """The job runs after every sync, and tables must survive that."""
    server = Lakekeeper(bootstrapped=True, warehouses=("other", "lake"))
    assert setup.prepare(server, "lake", setup.storage("lake", ENV)) == "renewed"
    [(path, body)] = server.sent
    assert path == "/management/v1/warehouse/id-lake/storage"
    assert body["storage-profile"]["bucket"] == "lake"


def test_lakekeeper_gives_no_access_to_files(setup: ModuleType) -> None:
    """Each client has its own S3 key; signing for others is not safe with SeaweedFS."""
    profile = setup.storage("lake", ENV)["storage-profile"]
    assert (profile["sts-enabled"], profile["remote-signing-enabled"]) == (False, False)


def test_only_ports_that_ask_for_a_key_are_open() -> None:
    """SeaweedFS shows every file on its other ports, and Lakekeeper has no login."""
    policies = {
        d["metadata"]["name"]: d for d in yaml.safe_load_all((FOLDER / "network.yaml").read_text())
    }
    everyone, hook = policies["seaweedfs"]["spec"]["ingress"]
    assert everyone == {"ports": [{"port": 8333}]}
    assert hook["from"] == [
        {"podSelector": {"matchLabels": {"app.kubernetes.io/component": "bucket-hook"}}}
    ]
    assert policies["trino"]["spec"]["ingress"] == [{"ports": [{"port": 8443}]}]
    # an empty selector: all pods of this namespace
    assert policies["lakekeeper"]["spec"]["ingress"] == [{"from": [{"podSelector": {}}]}]


def test_no_key_is_written_in_a_settings_file(trino: dict[str, Any]) -> None:
    """They come from Secrets that `make up` creates."""
    assert "s3.aws-secret-key=${ENV:AWS_SECRET_ACCESS_KEY}" in trino["catalogs"]["lake"]
    seaweedfs = yaml.safe_load((ROOT / "infra/values/seaweedfs.yaml").read_text())
    assert seaweedfs["allInOne"]["s3"]["existingConfigSecret"] == "s3-identities"
    assert seaweedfs["allInOne"]["s3"]["enableAuth"] is True
    assert seaweedfs["global"]["seaweedfs"]["createClusterRole"] is False


def test_trino_asks_everybody_for_a_password(trino: dict[str, Any]) -> None:
    """With HTTPS and a password type, Trino itself refuses plain HTTP."""
    config = trino["server"]["config"]
    assert config["authenticationType"] == "PASSWORD" and config["https"]["enabled"] is True
    assert trino["auth"] == {"passwordAuthSecret": "trino-users"}
    assert "insecure" not in json.dumps(trino)


def test_the_catalog_of_the_truth_has_a_key_of_its_own(trino: dict[str, Any]) -> None:
    """The catalog that agents query could not open a file of the truth even by mistake."""
    secrets = {
        e["name"]: e["valueFrom"]["secretKeyRef"]["name"] for e in trino["env"] if "valueFrom" in e
    }
    used = {
        name: {secrets[v] for v in re.findall(r"\$\{ENV:(\w+)\}", text)}
        for name, text in trino["catalogs"].items()
        if text
    }
    assert used == {"lake": {"s3-trino"}, "truth": {"s3-trino-truth"}}
    for name in used:
        assert f"iceberg.rest-catalog.warehouse={name}\n" in trino["catalogs"][name]


def first_match(rules: list[dict[str, Any]], user: str, **asked: str) -> dict[str, Any] | None:
    """The rule Trino would use: the first whose patterns all fit; no pattern fits anything."""
    for rule in rules:
        if all(re.fullmatch(rule.get(k, ".*"), v) for k, v in {"user": user, **asked}.items()):
            return rule
    return None


@pytest.mark.parametrize("user", ["agents", "test", "administrator", ""])
def test_nobody_but_admin_gets_near_the_truth(trino: dict[str, Any], user: str) -> None:
    """No rule that fits means no access."""
    rules = json.loads(trino["accessControl"]["rules"]["rules.json"])
    assert first_match(rules["catalogs"], user, catalog="truth") is None
    assert first_match(rules["tables"], user, catalog="truth", schema="shop") is None
    assert first_match(rules["schemas"], user, catalog="truth", schema="shop") is None
    # the text of somebody else's query could tell it, and so could the system tables
    assert "view" not in (first_match(rules["queries"], user) or {"allow": []})["allow"]
    assert first_match(rules["catalogs"], user, catalog="system") is None
    assert not rules.get("impersonation")


def test_agents_only_read_the_schemas_that_are_listed(trino: dict[str, Any]) -> None:
    """A list of what is allowed: a new schema stays hidden until somebody adds it."""
    rules = json.loads(trino["accessControl"]["rules"]["rules.json"])
    catalog = first_match(rules["catalogs"], "agents", catalog="lake")
    assert catalog and catalog["allow"] == "read-only"
    for schema in ("bronze", "silver", "gold", "features"):
        rule = first_match(rules["tables"], "agents", catalog="lake", schema=schema)
        assert rule and rule["privileges"] == ["SELECT"]
    for schema in ("probe", "labels", "gold_labels"):
        assert first_match(rules["tables"], "agents", catalog="lake", schema=schema) is None


@pytest.mark.skipif(shutil.which("kubectl") is None, reason="kubectl not installed")
@pytest.mark.parametrize("folder", ["postgres", "lakehouse"])
def test_both_postgres_come_from_the_same_base(folder: str) -> None:
    """Same image and settings, each in its own namespace with its own volume."""
    command = ["kubectl", "kustomize", str(ROOT / "infra/k8s" / folder)]
    out = subprocess.run(command, capture_output=True, text=True, check=True).stdout
    [postgres] = [d for d in yaml.safe_load_all(out) if d["kind"] == "StatefulSet"]
    assert postgres["metadata"]["namespace"] == folder
    [container] = postgres["spec"]["template"]["spec"]["containers"]
    assert container["image"].startswith("pgvector/pgvector:") and container["resources"]["limits"]
