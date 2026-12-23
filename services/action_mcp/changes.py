"""Turn an allowed action into one JSON patch, and show what it would change."""

import json
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from services.action_mcp.allowlist import (
    FLAG_MAP,
    NAMESPACE,
    Allowed,
    NotAllowedError,
    Restart,
    Risk,
    Rollback,
    Scale,
    ToggleFlag,
)
from services.common.http import BackendError

FLAG_FILE = "demo.flagd.json"
REVISION = "deployment.kubernetes.io/revision"
RESTARTED = "kubectl.kubernetes.io/restartedAt"
HASH = "pod-template-hash"
DEPLOYMENTS_PATH = f"/apis/apps/v1/namespaces/{NAMESPACE}/deployments"
REPLICASETS_PATH = f"/apis/apps/v1/namespaces/{NAMESPACE}/replicasets"
FLAGS_PATH = f"/api/v1/namespaces/{NAMESPACE}/configmaps/{FLAG_MAP}"
JSON_PATCH = "application/json-patch+json"
BOOKKEEPING = {"managedFields", "resourceVersion", "generation"}
Json = Mapping[str, Any]


class Cluster(Protocol):
    """The two requests that are needed; there is no way to delete or create."""

    async def get(self, path: str, params: Mapping[str, str | int] | None = None) -> Any:
        """Read an object."""

    async def patch(
        self, path: str, body: Any, content_type: str, params: Mapping[str, str | int]
    ) -> Any:
        """Change an object."""


@dataclass(frozen=True)
class Plan:
    """A patch that was tried with a dry run."""

    path: str
    patch: list[dict[str, Any]]
    risk: Risk
    diff: str


def template_of(item: Json) -> dict[str, Any]:
    """Pod template of a ReplicaSet as its Deployment had it."""
    template: dict[str, Any] = json.loads(json.dumps(item["spec"]["template"]))
    template["metadata"].get("labels", {}).pop(HASH, None)
    return template


def version_of(item: Json) -> dict[str, Any]:
    """The template without the mark of a restart, which is not another version."""
    template = template_of(item)
    metadata = template["metadata"]
    marks = metadata.pop("annotations", {})
    metadata["annotations"] = {key: value for key, value in marks.items() if key != RESTARTED}
    return template


def older_template(deployment: Json, history: Iterable[Json], revision: int | None) -> Any:
    """The pod template to go back to. The current revision is always the highest one."""
    uid = deployment["metadata"]["uid"]
    older = {
        int(item["metadata"]["annotations"][REVISION]): item
        for item in history
        if any(owner["uid"] == uid for owner in item["metadata"].get("ownerReferences", []))
        and version_of(item) != version_of(deployment)
    }
    if not older:
        raise NotAllowedError("There is no older version to go back to.")
    if revision is not None and revision not in older:
        known = ", ".join(map(str, sorted(older)))
        raise NotAllowedError(f"Revision {revision} is not an older version. Available: {known}.")
    return template_of(older[max(older) if revision is None else revision])


def flag_off(text: str, name: str) -> str:
    """The flag file with one flag off and its formatting kept."""
    config = json.loads(text)
    flag = config["flags"].get(name)
    if flag is None:
        known = ", ".join(sorted(config["flags"]))
        raise NotAllowedError(f"There is no flag {name!r}. Flags: {known}.")
    if "off" not in flag["variants"]:
        raise NotAllowedError(f"Flag {name} has no value 'off'.")
    flag["defaultVariant"] = "off"
    return json.dumps(config, indent=2, ensure_ascii=False) + "\n"


def patch_of(
    action: Allowed, current: Json, history: Iterable[Json], now: datetime
) -> list[dict[str, Any]]:
    """The patch for an action. It fails if the object is changed before it is applied."""
    operation: dict[str, Any]
    match action:
        case Rollback():
            template = older_template(current, history, action.params.revision)
            operation = {"op": "replace", "path": "/spec/template", "value": template}
        case Scale():
            operation = {
                "op": "replace",
                "path": "/spec/replicas",
                "value": action.params.replicas,
            }
        case Restart():
            marks = dict(current["spec"]["template"]["metadata"].get("annotations", {}))
            marks[RESTARTED] = now.strftime("%Y-%m-%dT%H:%M:%SZ")
            path = "/spec/template/metadata/annotations"
            operation = {"op": "add", "path": path, "value": marks}  # add also replaces
        case ToggleFlag():
            text = flag_off(current["data"][FLAG_FILE], action.params.flag)
            operation = {"op": "replace", "path": f"/data/{FLAG_FILE}", "value": text}
    # The status of a Deployment changes its resourceVersion all the time; a ConfigMap has no
    # generation.
    field = "resourceVersion" if isinstance(action, ToggleFlag) else "generation"
    unchanged = {"op": "test", "path": f"/metadata/{field}", "value": current["metadata"][field]}
    return [unchanged, operation]


def risk_of(action: Allowed, current: Json) -> Risk:
    """Less capacity and older code can make things worse; the others hardly can."""
    match action:
        case Rollback():
            return "medium"
        case Scale() if action.params.replicas < current["spec"]["replicas"]:
            return "medium"
        case _:
            return "low"


def flat(value: Any, path: str = "") -> Iterator[tuple[str, str]]:
    """Every value of an object with its path; items of a list are known by their name."""
    if isinstance(value, Mapping) and value:
        for key, item in value.items():
            yield from flat(item, f"{path}.{key}" if path else str(key))
    elif isinstance(value, list) and value:
        for index, item in enumerate(value):
            label = item.get("name", index) if isinstance(item, Mapping) else index
            yield from flat(item, f"{path}[{label}]")
    else:
        yield path, json.dumps(value, ensure_ascii=False)


def visible(item: Json) -> dict[str, str]:
    """What a person would compare, without status and bookkeeping."""
    metadata = {key: value for key, value in item["metadata"].items() if key not in BOOKKEEPING}
    shown = {key: value for key, value in item.items() if key != "status"} | {"metadata": metadata}
    if FLAG_FILE in item.get("data", {}):
        shown["data"] = {FLAG_FILE: json.loads(item["data"][FLAG_FILE])}
    return dict(flat(shown))


def difference(before: Json, after: Json) -> str:
    """One line per removed (-) and added (+) value."""
    old, new = visible(before), visible(after)
    lines = []
    for path in sorted(old.keys() | new.keys()):
        if old.get(path) != new.get(path):
            secret = ".env[" in path and path.endswith(".value")  # can hold a password
            for sign, side in (("-", old), ("+", new)):
                if path in side:
                    lines.append(f"{sign}{path}: {'(hidden)' if secret else side[path]}")
    return "\n".join(lines)


async def dry_run(cluster: Cluster, action: Allowed, now: datetime) -> Plan:
    """Let Kubernetes try the action without storing it."""
    flags = isinstance(action, ToggleFlag)
    path = FLAGS_PATH if flags else f"{DEPLOYMENTS_PATH}/{action.target.name}"
    try:
        current = await cluster.get(path)
        history = (
            (await cluster.get(REPLICASETS_PATH))["items"] if isinstance(action, Rollback) else []
        )
        patch = patch_of(action, current, history, now)
        after = await cluster.patch(
            path, patch, JSON_PATCH, {"dryRun": "All", "fieldManager": "action-mcp"}
        )
    except BackendError as err:
        if err.status == 404:
            raise NotAllowedError(f"{action.target.name} does not exist.") from err
        if err.status in (409, 422):
            raise NotAllowedError("Kubernetes refuses this change; look again and retry.") from err
        raise
    diff = difference(current, after)
    if not diff:
        raise NotAllowedError("Nothing would change: it is already so.")
    return Plan(path=path, patch=patch, risk=risk_of(action, current), diff=diff)


async def apply(cluster: Cluster, plan: Plan) -> None:
    """Send the patch of a plan for real. Kubernetes refuses it if the object has changed."""
    try:
        await cluster.patch(plan.path, plan.patch, JSON_PATCH, {"fieldManager": "action-mcp"})
    except BackendError as err:
        if err.status in (404, 409, 422):
            raise NotAllowedError(
                "Not applied: the target has changed since the proposal. Propose again."
            ) from err
        if err.status is None:  # sent, but the answer is lost
            raise BackendError(
                f"{err}. The change may or may not be active: check before proposing again."
            ) from err
        raise
