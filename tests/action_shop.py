"""A small shop for the action tests, with a fake Kubernetes that notes every request."""

import copy
import json
from collections.abc import Mapping
from typing import Any

from services.common.http import BackendError

APPS = "/apis/apps/v1/namespaces/shop"
FLAGS = "/api/v1/namespaces/shop/configmaps/flagd-config"
REVISION = "deployment.kubernetes.io/revision"
RESTARTED = "kubectl.kubernetes.io/restartedAt"


def template(image: str, restarted: str | None = None) -> dict[str, Any]:
    """A pod template with a password in it."""
    marks = {RESTARTED: restarted} if restarted else {}
    env = [{"name": "PASSWORD", "value": f"secret-of-{image}"}]
    return {
        "metadata": {"labels": {"app": "currency"}, "annotations": marks},
        "spec": {"containers": [{"name": "currency", "image": image, "env": env}]},
    }


def deployment(name: str, revision: int, pod: dict[str, Any], replicas: int = 2) -> dict[str, Any]:
    """A Deployment as the API returns it."""
    return {
        "kind": "Deployment",
        "metadata": {
            "name": name,
            "namespace": "shop",
            "uid": f"uid-{name}",
            "generation": 7,
            "resourceVersion": "100",
            "annotations": {REVISION: str(revision)},
        },
        "spec": {"replicas": replicas, "template": pod},
        "status": {"readyReplicas": replicas},
    }


def replica_set(name: str, revision: int, pod: dict[str, Any]) -> dict[str, Any]:
    """The ReplicaSet of one revision, with the label that Kubernetes adds."""
    pod = copy.deepcopy(pod)
    pod["metadata"]["labels"]["pod-template-hash"] = f"hash{revision}"
    return {
        "metadata": {
            "name": f"{name}-hash{revision}",
            "annotations": {REVISION: str(revision)},
            "ownerReferences": [{"uid": f"uid-{name}", "name": name}],
        },
        "spec": {"template": pod},
    }


def flag_map() -> dict[str, Any]:
    """The flag file: one fault is on, one is off, one cannot be turned off."""
    onoff = {"on": True, "off": False}
    flags = {
        "paymentFailure": {"variants": {"50%": 0.5, "off": 0}, "defaultVariant": "50%"},
        "adHighCpu": {"variants": onoff, "defaultVariant": "off"},
        "banner": {"variants": {"red": 1, "blue": 2}, "defaultVariant": "red"},
    }
    return {
        "kind": "ConfigMap",
        "metadata": {"name": "flagd-config", "namespace": "shop", "resourceVersion": "55"},
        "data": {"demo.flagd.json": json.dumps({"flags": flags}, indent=2) + "\n"},
    }


class FakeCluster:
    """Answers GET, and applies a patch to a copy only, like a server-side dry run."""

    def __init__(self) -> None:
        """`currency` had version 1, a bad version 2, and a restart of it; `payment` only one."""
        good, bad = template("demo:1"), template("demo:2")
        restarted = template("demo:2", "2026-12-24T01:00:00Z")
        self.objects: dict[str, Any] = {
            f"{APPS}/deployments/currency": deployment("currency", 5, restarted),
            f"{APPS}/deployments/payment": deployment("payment", 1, good),
            f"{APPS}/replicasets": {
                "items": [
                    replica_set("currency", 3, good),
                    replica_set("currency", 4, bad),
                    replica_set("currency", 5, restarted),
                    replica_set("payment", 1, good),
                    replica_set("other", 2, template("other:9")),
                ]
            },
            FLAGS: flag_map(),
        }
        self.requests: list[tuple[str, str, Mapping[str, Any]]] = []
        self.patched: dict[str, Any] | None = None
        self.fails: BackendError | None = None

    async def get(self, path: str, params: Mapping[str, str | int] | None = None) -> Any:
        """An object, or 404."""
        self.requests.append(("GET", path, params or {}))
        if path not in self.objects:
            raise BackendError("Kubernetes answered with status 404", 404)
        return copy.deepcopy(self.objects[path])

    async def patch(
        self, path: str, body: Any, content_type: str, params: Mapping[str, str | int]
    ) -> Any:
        """The object as it would be."""
        self.requests.append(("PATCH", path, params))
        assert content_type == "application/json-patch+json"
        if self.fails:
            raise self.fails
        result = copy.deepcopy(self.objects[path])
        for step in body:
            *parents, last = (p.replace("~1", "/") for p in step["path"].split("/")[1:])
            place = result
            for key in parents:
                place = place[key]
            if step["op"] == "test":
                assert place[last] == step["value"]
            else:
                place[last] = step["value"]
        result["metadata"]["generation"] = 8
        self.patched = result
        return result


def action(kind: str, name: str, **params: Any) -> dict[str, Any]:
    """An action as the model sends it."""
    target = {
        "namespace": "shop",
        "kind": "ConfigMap" if kind == "toggle_flag" else "Deployment",
        "name": name,
    }
    return {"kind": kind, "target": target, "params": params}
