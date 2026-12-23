"""get_recent_changes without a cluster: comparing snapshots of the shop."""

import copy
import json
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from services.common.http import BackendError
from services.opsdata_mcp.backends.base import Change, ChangeKind
from services.opsdata_mcp.backends.changes import ChangeLog

NOW = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)


def at(minutes: float) -> str:
    """A Kubernetes timestamp some minutes ago."""
    return (NOW - timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")


def deployment(image: str = "demo:1", replicas: int = 1, changed: float = 600) -> dict[str, Any]:
    """A Deployment whose spec changed some minutes ago."""
    fields = [
        {"manager": "argocd-controller", "operation": "Apply", "time": at(600)},
        {"manager": "chaos-injector", "operation": "Update", "time": at(changed)},
        {"manager": "c", "operation": "Update", "subresource": "status", "time": at(0)},
    ]
    container = {"name": "currency", "image": image, "env": [{"name": "A", "value": "1"}]}
    return {
        "metadata": {
            "name": "currency",
            "managedFields": fields,
            "annotations": {"deployment.kubernetes.io/revision": "1"},
        },
        "spec": {"replicas": replicas, "template": {"spec": {"containers": [container]}}},
    }


def flags(variant: str = "off", changed: float = 600) -> dict[str, Any]:
    """The flagd ConfigMap."""
    config = {"flags": {"paymentFailure": {"defaultVariant": variant}}}
    return {
        "metadata": {"managedFields": [{"manager": "k", "operation": "U", "time": at(changed)}]},
        "data": {"demo.flagd.json": json.dumps(config)},
    }


def replica_set(image: str, revision: int, created: float) -> dict[str, Any]:
    """A ReplicaSet of the Deployment."""
    return {
        "metadata": {
            "ownerReferences": [{"kind": "Deployment", "name": "currency"}],
            "annotations": {"deployment.kubernetes.io/revision": str(revision)},
            "creationTimestamp": at(created),
        },
        "spec": deployment(image)["spec"],
    }


def log_of(*snapshots: tuple[dict[str, Any], dict[str, Any]]) -> ChangeLog:
    """A log that saw these snapshots."""
    log = ChangeLog()
    for index, (deployed, flag_map) in enumerate(snapshots):
        log.observe([deployed], [], flag_map, NOW if index else NOW - timedelta(minutes=100))
    return log


def only(log: ChangeLog, service: str | None = None) -> Change:
    """The single change of the last hour."""
    [change] = log.since(service, "1h", NOW).changes
    return change


@pytest.mark.parametrize(
    ("after", "kind", "detail"),
    [
        (deployment("demo:2", changed=3), "deploy", "image demo:1 -> demo:2"),
        (deployment(replicas=3, changed=3), "scale", "replicas 1 -> 3"),
    ],
)
def test_deploy_and_scale(after: dict[str, Any], kind: ChangeKind, detail: str) -> None:
    """The time is when Kubernetes accepted the change, not when it was noticed."""
    change = only(log_of((deployment(), flags()), (after, flags())))
    assert change == Change(ts=at(3), kind=kind, target="currency", detail=detail)


def test_kubectl_scale_leaves_no_time() -> None:
    """Then the time is when the server noticed, a few seconds later."""
    scaled = deployment(replicas=2)
    entry = {"manager": "kubectl", "operation": "Update", "subresource": "scale", "time": None}
    scaled["metadata"]["managedFields"].append(entry)
    del scaled["metadata"]["managedFields"][0]["time"]
    assert only(log_of((deployment(), flags()), (scaled, flags()))).ts == at(0)


def test_flags_are_shown_for_every_service() -> None:
    """Nothing in Kubernetes says which service a flag changes."""
    log = log_of((deployment(), flags()), (deployment(), flags("50%", changed=2)))
    expected = Change(ts=at(2), kind="flag", target="paymentFailure", detail="off -> 50%")
    assert only(log) == only(log, "currency") == only(log, "payment") == expected


def test_a_restart_and_a_setting() -> None:
    """Only names of variables: values can be secrets."""
    restarted, configured = deployment(changed=3), deployment(changed=2)
    annotations = {"kubectl.kubernetes.io/restartedAt": at(3)}
    restarted["spec"]["template"]["metadata"] = {"annotations": annotations}
    configured["spec"]["template"]["metadata"] = {"annotations": annotations}
    container = configured["spec"]["template"]["spec"]["containers"][0]
    container["env"] = [{"name": "A", "value": "hunter2"}, {"name": "B", "value": "x"}]
    container["resources"] = {"limits": {"memory": "64Mi"}}
    log = log_of((deployment(), flags()), (restarted, flags()), (configured, flags()))
    config, restart = log.since("currency", "1h", NOW).changes
    assert (restart.kind, restart.detail) == ("deploy", "restarted")
    assert config.kind == "config"
    assert config.detail == 'env A, B changed; resources {} -> {"limits": {"memory": "64Mi"}}'


def test_other_services_and_old_changes_are_left_out() -> None:
    """Both filters."""
    log = log_of((deployment(), flags()), (deployment("demo:2", changed=90), flags()))
    assert log.since("payment", "2h", NOW).changes == []
    assert log.since("currency", "1h", NOW).changes == []
    assert len(log.since("currency", "2h", NOW).changes) == 1


def test_nothing_changed() -> None:
    """Status updates and a re-sync touch the object, but not its settings."""
    synced = copy.deepcopy(deployment(changed=1))
    synced["metadata"]["annotations"]["argocd.argoproj.io/tracking-id"] = "x"
    assert (
        log_of((deployment(), flags()), (synced, flags(changed=1))).since(None, "1h", NOW).changes
        == []
    )


def test_history_from_before_the_server_started() -> None:
    """The first snapshot knows new versions, a rollback to an old one, and flags that are on."""
    log = ChangeLog()
    current = deployment("demo:1", changed=10)
    current["metadata"]["annotations"]["deployment.kubernetes.io/revision"] = "3"
    history = [replica_set("demo:1", 3, 600), replica_set("demo:2", 2, 20)]
    log.observe([current], history, flags("50%", changed=5), NOW)
    assert log.since(None, "1h", NOW).changes == [
        Change(ts=at(5), kind="flag", target="paymentFailure", detail="unknown -> 50%"),
        Change(ts=at(10), kind="deploy", target="currency", detail="image demo:2 -> demo:1"),
        Change(ts=at(20), kind="deploy", target="currency", detail="image demo:1 -> demo:2"),
    ]


def test_answers_never_name_who_changed_it() -> None:
    """The manager of a field would give an injected fault away."""
    log = log_of((deployment(), flags()), (deployment("demo:2", changed=3), flags("on", 3)))
    assert "chaos" not in log.since(None, "1h", NOW).model_dump_json()


def test_a_blind_log_says_so() -> None:
    """An empty answer would mean that nothing changed."""
    with pytest.raises(BackendError):
        ChangeLog().since(None, "1h", NOW)
    log = log_of((deployment(), flags()))
    with pytest.raises(BackendError):
        log.since(None, "1h", NOW + timedelta(minutes=5))
