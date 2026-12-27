"""The lakehouse without a cluster: its setup job, its network rules and its settings."""

import importlib.util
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
    assert setup.prepare(server, setup.warehouse(ENV)) == "created"
    [(first, _), (second, body)] = server.sent
    assert (first, second) == ("/management/v1/bootstrap", "/management/v1/warehouse")
    assert body["warehouse-name"] == "lake"
    assert body["storage-credential"]["aws-secret-access-key"] == "key"


def test_repeating_the_setup_only_renews_the_key(setup: ModuleType) -> None:
    """The job runs after every sync, and tables must survive that."""
    server = Lakekeeper(bootstrapped=True, warehouses=("other", "lake"))
    assert setup.prepare(server, setup.warehouse(ENV)) == "renewed"
    [(path, body)] = server.sent
    assert path == "/management/v1/warehouse/id-lake/storage"
    assert body["storage-profile"]["bucket"] == "lake"


def test_lakekeeper_gives_no_access_to_files(setup: ModuleType) -> None:
    """Each client has its own S3 key; signing for others is not safe with SeaweedFS."""
    profile = setup.warehouse(ENV)["storage-profile"]
    assert (profile["sts-enabled"], profile["remote-signing-enabled"]) == (False, False)


def test_only_ports_that_ask_for_a_key_are_open() -> None:
    """SeaweedFS shows every file on its other ports; Lakekeeper and Trino have no login."""
    policies = {
        d["metadata"]["name"]: d for d in yaml.safe_load_all((FOLDER / "network.yaml").read_text())
    }
    everyone, hook = policies["seaweedfs"]["spec"]["ingress"]
    assert everyone == {"ports": [{"port": 8333}]}
    assert hook["from"] == [
        {"podSelector": {"matchLabels": {"app.kubernetes.io/component": "bucket-hook"}}}
    ]
    for name in ("lakekeeper", "trino"):  # an empty selector: all pods of this namespace
        assert policies[name]["spec"]["ingress"] == [{"from": [{"podSelector": {}}]}]


def test_no_key_is_written_in_a_settings_file() -> None:
    """They come from Secrets that `make up` creates."""
    trino = yaml.safe_load((ROOT / "infra/values/trino.yaml").read_text())
    assert "s3.aws-secret-key=${ENV:AWS_SECRET_ACCESS_KEY}" in trino["catalogs"]["lake"]
    seaweedfs = yaml.safe_load((ROOT / "infra/values/seaweedfs.yaml").read_text())
    assert seaweedfs["allInOne"]["s3"]["existingConfigSecret"] == "s3-identities"
    assert seaweedfs["allInOne"]["s3"]["enableAuth"] is True
    assert seaweedfs["global"]["seaweedfs"]["createClusterRole"] is False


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
