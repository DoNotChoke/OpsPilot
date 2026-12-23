"""A small shop for the action tests, with fake backends that note what is done to them."""

import copy
import json
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from services.action_mcp.allowlist import NotAllowedError
from services.action_mcp.store import Event, Proposal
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
        "status": {
            "observedGeneration": 7,
            "replicas": replicas,
            "updatedReplicas": replicas,
            "availableReplicas": replicas,
        },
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
    """Answers GET and PATCH. With dryRun=All, the patch changes a copy only."""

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
                if place[last] != step["value"]:
                    raise BackendError("Kubernetes answered with status 422", 422)
            else:
                place[last] = step["value"]
        result["metadata"]["generation"] = 8
        self.patched = result
        if params.get("dryRun") != "All":
            result.get("status", {})["observedGeneration"] = 8  # the rollout is done at once
            self.objects[path] = result
        return result


class FakeStore:
    """Keeps proposals and events in memory. Nothing expires."""

    def __init__(self) -> None:
        """Empty and working."""
        self.saved: list[Proposal] = []
        self.used: set[str] = set()
        self.recorded: list[Event] = []
        self.down = False

    def check(self) -> None:
        """Fail if the store is down."""
        if self.down:
            raise BackendError("Postgres failed: OperationalError")

    async def save(self, proposal: Proposal) -> datetime:
        """Keep a proposal."""
        self.check()
        self.saved.append(proposal)
        return datetime(2026, 12, 24, 9, 15, tzinfo=UTC)

    async def claim(self, proposal_id: str) -> Proposal:
        """Give a proposal out once."""
        self.check()
        found = [p for p in self.saved if p.id == proposal_id and p.id not in self.used]
        if not found:
            raise NotAllowedError("There is no such proposal.")
        self.used.add(proposal_id)
        return found[0]

    async def record(self, event: Event) -> None:
        """Keep an event."""
        self.check()
        self.recorded.append(event)

    async def events(self, incident_id: str) -> list[Event]:
        """The events of an incident, all at the same time."""
        self.check()
        ts = "2026-12-24T09:00:00Z"
        mine = [e for e in self.recorded if e.incident_id == incident_id]
        return [Event(e.id, e.incident_id, e.tool, e.outcome, e.detail, ts) for e in mine]


class FakeMetrics:
    """Answers every query: a healthy service, unless a word of the query has another value."""

    def __init__(self, **values: float | None) -> None:
        """For example rate=0; None is a query without a result."""
        self.values = {"quantile_over_time": 2.0, "rate": 2.0} | values

    async def query(self, promql: str) -> list[Any]:
        """The value of the first part of the query that is known."""
        for part, name in PARTS.items():
            if part in promql:
                value = self.values.get(name)
                return [] if value is None else [{"value": [0, str(value)]}]
        raise AssertionError(promql)


# In this order, since the usual rate contains the rate.
PARTS = {
    "quantile_over_time": "quantile_over_time",
    "_failed_total": "errors",
    "histogram_quantile": "p99_ms",
    "restarts_total": "restarts",
    "status_ready": "unready_pods",
    "cpu_usage": "cpu_saturation",
    "working_set": "memory_saturation",
    "request_total": "rate",
}


def action(kind: str, name: str, **params: Any) -> dict[str, Any]:
    """An action as the model sends it."""
    target = {
        "namespace": "shop",
        "kind": "ConfigMap" if kind == "toggle_flag" else "Deployment",
        "name": name,
    }
    return {"kind": kind, "target": target, "params": params}
