"""What changed in the shop, by comparing snapshots of its Deployments and feature flags.

Kubernetes keeps no history of a ConfigMap or of a scaling, so the server looks every few
seconds and remembers the differences.
"""

import asyncio
import json
import logging
import ssl
from collections import deque
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from pathlib import Path
from typing import Any

from services.opsdata_mcp.backends.base import (
    BackendError,
    Change,
    ChangeKind,
    HttpSource,
    RecentChanges,
    span_of,
)

logger = logging.getLogger(__name__)

CREDENTIALS = Path("/var/run/secrets/kubernetes.io/serviceaccount")
REVISION = "deployment.kubernetes.io/revision"
RESTARTED = "kubectl.kubernetes.io/restartedAt"
STALE = timedelta(minutes=1)
Json = Mapping[str, Any]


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


class ChangeLog:
    """Differences between snapshots, in memory. Never says who made a change."""

    def __init__(self) -> None:
        """Start without knowledge."""
        self._specs: dict[str, Json] = {}
        self._flags: dict[str, str] | None = None
        self._changes: deque[Change] = deque(maxlen=1000)
        self._seen: datetime | None = None

    def observe(
        self, deployments: Iterable[Json], history: Iterable[Json], flag_map: Json, now: datetime
    ) -> None:
        """Compare with the last snapshot. The first one looks at `history` instead."""
        first, history = self._seen is None, list(history)
        for item in deployments:
            name, spec = item["metadata"]["name"], item["spec"]
            old, self._specs[name] = self._specs.get(name), spec
            if first:
                self._changes.extend(rollouts(item, history, now))
            elif old:
                self._compare(item, old, now)
        served, ts = variants(flag_map), changed_at(flag_map, self._seen, now)
        before = self._flags if self._flags is not None else dict.fromkeys(served, "off")
        for flag in sorted(served.keys() | before.keys()):
            one, two = before.get(flag, "none"), served.get(flag, "none")
            if one != two:
                detail = f"{'unknown' if first else one} -> {two}"
                self._changes.append(Change(ts=ts, kind="flag", target=flag, detail=detail))
        self._flags, self._seen = served, now

    def _compare(self, item: Json, old: Json, now: datetime) -> None:
        """Note what is different in one Deployment."""
        name, spec = item["metadata"]["name"], item["spec"]
        ts = changed_at(item, self._seen, now)
        if change := template_change(old["template"], spec["template"]):
            self._changes.append(Change(ts=ts, kind=change[0], target=name, detail=change[1]))
        one, two = old.get("replicas", 1), spec.get("replicas", 1)
        if one != two:
            detail = f"replicas {one} -> {two}"
            self._changes.append(Change(ts=ts, kind="scale", target=name, detail=detail))

    def since(self, service: str | None, since: str, now: datetime) -> RecentChanges:
        """Changes of a service, newest first. Flags are always included."""
        if self._seen is None or now - self._seen > STALE:
            raise BackendError("the state of the shop is not known at the moment")
        start = text(now - span_of(since))
        found = [
            change
            for change in self._changes
            if change.ts >= start and (service in (None, change.target) or change.kind == "flag")
        ]
        found.sort(key=lambda change: change.ts, reverse=True)
        return RecentChanges(since=since, changes=found)


class KubernetesChanges:
    """ChangeBackend on the Kubernetes API."""

    def __init__(self, url: str, namespace: str, interval: float = 5) -> None:
        """Watch one namespace with the pod's own ServiceAccount."""
        in_cluster = CREDENTIALS.exists()
        self._http = HttpSource(
            "Kubernetes",
            url,
            verify=_tls(CREDENTIALS / "ca.crt") if in_cluster else True,
            headers=_token if in_cluster else dict,
        )
        self._namespace, self._interval = namespace, interval
        self._log, self._first = ChangeLog(), True

    async def snapshot(self) -> None:
        """Look at the shop once."""
        apps = f"/apis/apps/v1/namespaces/{self._namespace}"
        flags = f"/api/v1/namespaces/{self._namespace}/configmaps/flagd-config"
        deployments, flag_map = await asyncio.gather(
            self._http.get(f"{apps}/deployments"), self._http.get(flags)
        )
        history = (await self._http.get(f"{apps}/replicasets"))["items"] if self._first else []
        self._log.observe(deployments["items"], history, flag_map, datetime.now(UTC))
        self._first = False

    async def watch(self) -> None:
        """Look again every few seconds, for as long as the server runs."""
        while True:
            try:
                await self.snapshot()
            except BackendError as err:
                logger.warning("no snapshot of the shop: %s", err)
            except Exception:  # keep looking; meanwhile the tool reports that it is blind
                logger.exception("cannot compare snapshots of the shop")
            await asyncio.sleep(self._interval)

    async def get_recent_changes(self, service: str | None, since: str) -> RecentChanges:
        """What the snapshots showed."""
        return self._log.since(service, since, datetime.now(UTC))


def _tls(ca: Path) -> ssl.SSLContext:
    """Trust the cluster's own certificate authority."""
    return ssl.create_default_context(cafile=str(ca))


def _token() -> dict[str, str]:
    """The pod's token. Kubernetes renews the file about every hour."""
    return {"Authorization": f"Bearer {(CREDENTIALS / 'token').read_text()}"}
