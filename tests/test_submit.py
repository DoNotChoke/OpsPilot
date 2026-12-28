"""The pod that `make spark` starts, with a kubectl that only remembers (P2-05)."""

import json
from typing import Any

import pytest

from lakehouse import submit


class Cluster:
    """Answers like kubectl; `phases` is what the pod goes through."""

    def __init__(self, *phases: str) -> None:
        """Start with these phases ahead."""
        self.phases = list(phases)
        self.calls: list[str] = []

    def __call__(self, *args: str, stdin: str | None = None) -> str:
        """One command."""
        if args[0] != "get":
            self.calls.append(args[0])
            return ""
        phase = self.phases.pop(0)
        states = [{"state": {"terminated": {"exitCode": 1}}}]
        return json.dumps(
            {"status": {"phase": phase, "containerStatuses": states}} if phase else {}
        )


@pytest.fixture
def manifest() -> submit.Pod:
    """Two jobs for one day."""
    return submit.pod(["raw_spans", "stg_spans", "--day", "2026-09-21"])


def test_the_jobs_become_arguments_of_the_pod(manifest: submit.Pod) -> None:
    """After what spark-submit itself reads."""
    args = manifest["spec"]["containers"][0]["args"]
    jobs = ["/app/lakehouse/spark/main.py", "raw_spans", "stg_spans", "--day", "2026-09-21"]
    assert args[-5:] == jobs and args[0].startswith("--master=")


@pytest.mark.parametrize("argv", [["nope", "--day", "2026-09-21"], ["raw_spans", "--day", "x"]])
def test_a_wrong_name_starts_no_pod(argv: list[str], capsys: Any) -> None:
    """The message lists the jobs that exist."""
    with pytest.raises(SystemExit):
        submit.pod(argv)
    assert "invalid" in capsys.readouterr().err


def test_a_second_run_waits_for_nobody(
    manifest: submit.Pod, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two runs could need more memory than there is, so the second is refused."""
    cluster = Cluster("Running")
    monkeypatch.setattr(submit, "_kubectl", cluster)
    with pytest.raises(submit.SubmitError, match="one run at a time"):
        submit.run(manifest)
    assert cluster.calls == []


def test_the_pod_is_removed_when_it_does_not_start(
    manifest: submit.Pod, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One left over from before is removed first."""
    cluster = Cluster("Failed", "Pending")
    monkeypatch.setattr(submit, "_kubectl", cluster)
    monkeypatch.setattr(submit, "START_SECONDS", -1)
    with pytest.raises(submit.SubmitError, match="does not get Running"):
        submit.run(manifest)
    assert cluster.calls == ["delete", "create", "delete"]
