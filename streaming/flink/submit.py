"""Start another job on the Flink cluster from this machine, next to those in infra/k8s/flink."""

import copy
import json
import subprocess
import time
from pathlib import Path
from typing import Any

import yaml

from target.injector import CONTEXT

JOBS = Path(__file__).resolve().parents[2] / "infra/k8s/flink/jobs.yaml"
KUBECTL = ["kubectl", "--context", CONTEXT, "-n", "lakehouse"]


class SubmitError(Exception):
    """Flink refused the job, or it failed; the text says why."""


def manifest(name: str, script: str, *args: str) -> dict[str, Any]:
    """A job like the ones of the cluster, with another script. It never uses an old state."""
    found: dict[str, Any] = copy.deepcopy(next(yaml.safe_load_all(JOBS.read_text())))
    found["metadata"] = {"name": name, "namespace": "lakehouse"}
    job = found["spec"]["job"]
    job["args"] = [*job["args"][:-1], f"/app/streaming/flink/{script}", *args]
    job["upgradeMode"] = "stateless"
    return found


def _kubectl(*args: str, stdin: str = "") -> str:
    """Run kubectl in the namespace of the lakehouse."""
    done = subprocess.run([*KUBECTL, *args], input=stdin, capture_output=True, text=True)
    if done.returncode:
        raise SubmitError(done.stderr.strip())
    return done.stdout


def start(name: str, script: str, *args: str) -> None:
    """Hand a job to the operator."""
    _kubectl("apply", "-f", "-", stdin=json.dumps(manifest(name, script, *args)))


def wait(name: str, state: str, seconds: float = 300) -> None:
    """Wait until a job is RUNNING or FINISHED."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        status = json.loads(_kubectl("get", "flinksessionjob", name, "-o", "json")).get(
            "status", {}
        )
        now = status.get("jobStatus", {}).get("state")
        if now == state:
            return
        if now == "FAILED" or status.get("error"):
            raise SubmitError(f"{name}: {status.get('error', now)[:600]}")
        time.sleep(3)
    raise SubmitError(f"{name} is not {state} after {seconds:.0f} s")


def remove(name: str) -> None:
    """Stop a job and forget it."""
    _kubectl("delete", "flinksessionjob", name, "--ignore-not-found")
