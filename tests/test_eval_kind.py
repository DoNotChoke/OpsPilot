"""Tests for the parts of the real world that need no cluster."""

import copy
from pathlib import Path
from typing import Any

import pytest

import evals.__main__ as command
from evals.kind import RESTARTED, differences
from evals.runner import Plan


def shop() -> dict[str, Any]:
    """One Deployment and one flag."""
    template = {
        "metadata": {"labels": {"app": "payment"}, "annotations": {"note": "x"}},
        "spec": {"containers": [{"name": "payment", "image": "payment:1"}]},
    }
    return {
        "deployments": {"payment": {"replicas": 1, "template": template}},
        "flags": {"paymentFailure": "off"},
    }


def test_an_untouched_shop_has_no_differences() -> None:
    """Then nothing is written, and no change shows up for the agents."""
    assert differences(shop(), shop()) == {"deployments": {}, "flags": {}}


def test_a_restart_is_not_put_back() -> None:
    """Removing its mark would restart the service again."""
    now = shop()
    now["deployments"]["payment"]["template"]["metadata"]["annotations"][RESTARTED] = "today"
    assert differences(shop(), now)["deployments"] == {}
    bare = shop()
    del bare["deployments"]["payment"]["template"]["metadata"]["annotations"]
    marked = copy.deepcopy(bare)
    marked["deployments"]["payment"]["template"]["metadata"]["annotations"] = {RESTARTED: "today"}
    assert differences(bare, marked)["deployments"] == {}


@pytest.mark.parametrize("what", ["replicas", "image"])
def test_what_an_agent_changed_is_put_back(what: str) -> None:
    """Scaling and rollback."""
    now = shop()
    if what == "replicas":
        now["deployments"]["payment"]["replicas"] = 2
    else:
        spec = now["deployments"]["payment"]["template"]["spec"]
        spec["containers"][0]["image"] = "payment:0"
    assert differences(shop(), now)["deployments"] == shop()["deployments"]


def test_a_flag_is_put_back() -> None:
    """With its old variant."""
    now = shop() | {"flags": {"paymentFailure": "50%"}}
    assert differences(shop(), now)["flags"] == {"paymentFailure": "off"}


def test_a_new_eval_keeps_its_plan_and_resume_finds_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """RESUME needs no scenarios."""
    monkeypatch.setattr(command, "REPORTS", tmp_path)
    plan, directory = command.open_eval("S01..S02", 2, "")
    assert plan == Plan(scenarios=["S01", "S02"], runs=2)
    assert command.open_eval("", 1, directory.name) == (plan, directory)
    with pytest.raises(FileNotFoundError):
        command.open_eval("", 1, "never")


def test_no_directory_is_made_for_a_typo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Otherwise reports/ fills with empty evals."""
    monkeypatch.setattr(command, "REPORTS", tmp_path)
    with pytest.raises(ValueError, match="scenario"):
        command.open_eval("S99", 1, "")
    assert list(tmp_path.iterdir()) == []
