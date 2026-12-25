"""What changed in the shop, by comparing snapshots of its Deployments and feature flags.

Kubernetes keeps no history of a ConfigMap or of a scaling, so whoever wants to know looks every
few seconds. Used by get_recent_changes and by the publisher of `change.events` (ADR 0010).
"""

import asyncio
import json
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from typing import Any, Literal

from pydantic import BaseModel

from services.common.kubernetes import kubernetes_api

REVISION = "deployment.kubernetes.io/revision"
RESTARTED = "kubectl.kubernetes.io/restartedAt"
ChangeKind = Literal["deploy", "config", "flag", "scale"]
Json = Mapping[str, Any]


class Change(BaseModel):
    """One change in the shop, with the fields of contracts/topics/change.events.schema.json."""

    ts: str
    kind: ChangeKind
    target: str
    detail: str


def text(moment: datetime) -> str:
    """A time as Kubernetes writes it."""
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def changed_at(item: Json, after: datetime | None, now: datetime) -> str:
    """When someone last wrote to an object; status updates do not count.

    `kubectl scale` leaves no time. If nothing was written `after` the last look, it is now.
    """
    fields = item["metadata"].get("managedFields", [])
    times = [f["time"] for f in fields if f.get("time") and f.get("subresource") != "status"]
    latest = str(max(times, default=""))
    earliest = text(after - timedelta(seconds=2)) if after else "0"
    return latest if latest >= earliest else text(now)


def containers(template: Json) -> dict[str, Json]:
    """Containers of a pod template by name."""
    return {container["name"]: container for container in template["spec"]["containers"]}


def template_change(old: Json, new: Json) -> tuple[ChangeKind, str] | None:
    """Kind and description of the difference between two pod templates."""
    before, after = containers(old), containers(new)
    images, settings = [], []
    for name in sorted(before.keys() | after.keys()):
        one, two = before.get(name, {}), after.get(name, {})
        if one.get("image") != two.get("image"):
            images.append(f"image {one.get('image')} -> {two.get('image')}")
        env = [{e["name"]: e for e in side.get("env", [])} for side in (one, two)]
        names = sorted(k for k in env[0].keys() | env[1].keys() if env[0].get(k) != env[1].get(k))
        if names:  # never the values: they can be secrets
            settings.append(f"env {', '.join(names)} changed")
        if one.get("resources", {}) != two.get("resources", {}):
            limits = [json.dumps(side.get("resources", {})) for side in (one, two)]
            settings.append(f"resources {limits[0]} -> {limits[1]}")
        rest = {"command", "args", "livenessProbe", "readinessProbe"}
        settings += [f"{key} changed" for key in sorted(rest) if one.get(key) != two.get(key)]
    if images:
        return "deploy", "; ".join(images + settings)
    if settings:
        return "config", "; ".join(settings)
    stamps = [side.get("metadata", {}).get("annotations", {}).get(RESTARTED) for side in (old, new)]
    return ("deploy", "restarted") if stamps[0] != stamps[1] else None


def variants(flag_map: Json) -> dict[str, str]:
    """The variant each feature flag serves."""
    flags = json.loads(flag_map["data"]["demo.flagd.json"])["flags"]
    return {name: str(flag["defaultVariant"]) for name, flag in flags.items()}


def rollouts(deployment: Json, history: Iterable[Json], now: datetime) -> list[Change]:
    """Deploys that the ReplicaSets of a Deployment still show, without the first one."""
    name = deployment["metadata"]["name"]
    sets = sorted(
        (
            item
            for item in history
            if any(owner["name"] == name for owner in item["metadata"].get("ownerReferences", []))
        ),
        key=lambda item: item["metadata"]["creationTimestamp"],
    )
    steps = [(new["metadata"]["creationTimestamp"], old, new) for old, new in pairwise(sets)]
    revision = deployment["metadata"].get("annotations", {}).get(REVISION)
    current = [s for s in sets if s["metadata"]["annotations"].get(REVISION) == revision]
    if current and current[0] is not sets[-1]:  # went back to an older version
        steps.append((changed_at(deployment, None, now), sets[-1], current[0]))
    changes = []
    for ts, old, new in steps:
        if change := template_change(old["spec"]["template"], new["spec"]["template"]):
            changes.append(Change(ts=ts, kind=change[0], target=name, detail=change[1]))
    return changes


class Comparison:
    """Compares each snapshot with the one before. Never says who made a change."""

    def __init__(self) -> None:
        """Start without knowledge."""
        self._specs: dict[str, Json] = {}
        self._flags: dict[str, str] | None = None
        self.seen: datetime | None = None

    def observe(
        self, deployments: Iterable[Json], history: Iterable[Json], flag_map: Json, now: datetime
    ) -> list[Change]:
        """What is new since the last snapshot. The first one looks at `history` instead."""
        first, history, changes = self.seen is None, list(history), list[Change]()
        served, ts = variants(flag_map), changed_at(flag_map, self.seen, now)
        for item in deployments:
            name, spec = item["metadata"]["name"], item["spec"]
            old, self._specs[name] = self._specs.get(name), spec
            if first:
                changes += rollouts(item, history, now)
            elif old:
                changes += self._compare(item, old, now)
        before = self._flags if self._flags is not None else dict.fromkeys(served, "off")
        for flag in sorted(served.keys() | before.keys()):
            one, two = before.get(flag, "none"), served.get(flag, "none")
            if one != two:
                detail = f"{'unknown' if first else one} -> {two}"
                changes.append(Change(ts=ts, kind="flag", target=flag, detail=detail))
        self._flags, self.seen = served, now
        return changes

    def _compare(self, item: Json, old: Json, now: datetime) -> Iterable[Change]:
        """What is different in one Deployment."""
        name, spec = item["metadata"]["name"], item["spec"]
        ts = changed_at(item, self.seen, now)
        if change := template_change(old["template"], spec["template"]):
            yield Change(ts=ts, kind=change[0], target=name, detail=change[1])
        one, two = old.get("replicas", 1), spec.get("replicas", 1)
        if one != two:
            yield Change(ts=ts, kind="scale", target=name, detail=f"replicas {one} -> {two}")


class ShopWatcher:
    """Takes the snapshots of one namespace from the Kubernetes API."""

    def __init__(self, url: str, namespace: str, comparison: Comparison) -> None:
        """Look with the pod's own ServiceAccount."""
        self._http = kubernetes_api(url)
        self._namespace, self._comparison = namespace, comparison

    async def look(self) -> list[Change]:
        """Look at the shop once and return what is new. Raises BackendError."""
        apps = f"/apis/apps/v1/namespaces/{self._namespace}"
        flags = f"/api/v1/namespaces/{self._namespace}/configmaps/flagd-config"
        deployments, flag_map = await asyncio.gather(
            self._http.get(f"{apps}/deployments"), self._http.get(flags)
        )
        first = self._comparison.seen is None
        history = (await self._http.get(f"{apps}/replicasets"))["items"] if first else []
        now = datetime.now(UTC)
        return self._comparison.observe(deployments["items"], history, flag_map, now)
