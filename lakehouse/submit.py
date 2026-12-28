"""`make spark`: run jobs in a pod on the cluster, show their log and remove the pod."""

import json
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import yaml

from lakehouse.spark.main import arguments
from target.injector import CONTEXT

POD = Path(__file__).with_name("spark") / "pod.yaml"
ENDED = ("Succeeded", "Failed")
START_SECONDS = 60

Pod = dict[str, Any]


class SubmitError(Exception):
    """The pod could not run; the text says why."""


def pod(argv: Sequence[str]) -> Pod:
    """The pod that runs main.py with these arguments."""
    arguments(argv)  # a wrong name stops here and not in the pod
    found: Pod = yaml.safe_load(POD.read_text())
    found["spec"]["containers"][0]["args"] += argv
    return found


def _kubectl(*args: str, stdin: str | None = None) -> str:
    """Run kubectl in the namespace of the lakehouse."""
    command = ["kubectl", "--context", CONTEXT, "-n", "lakehouse", *args]
    done = subprocess.run(command, input=stdin, capture_output=True, text=True, check=False)
    if done.returncode:
        raise SubmitError(done.stderr.strip())
    return done.stdout


def _status(name: str) -> dict[str, Any]:
    """The status of the pod, empty if there is none."""
    found = _kubectl("get", "pod", name, "--ignore-not-found", "-o", "json")
    return dict(json.loads(found)["status"]) if found else {}


def _wait(name: str, phases: Sequence[str], seconds: float) -> dict[str, Any]:
    """Wait until the pod is in one of the phases."""
    end = time.monotonic() + seconds
    while (status := _status(name)).get("phase") not in phases:
        if not status or time.monotonic() > end:
            states = [each["state"] for each in status.get("containerStatuses", [])]
            raise SubmitError(f"the pod {name} does not get {'/'.join(phases)}: {states}")
        time.sleep(1)
    return status


def run(manifest: Pod, show: Callable[[str], object] = print) -> int:
    """Run the pod, pass on each line of its log, and return its exit code."""
    name = manifest["metadata"]["name"]
    phase = _status(name).get("phase")
    if phase and phase not in ENDED:
        raise SubmitError(f"the pod {name} is still running; one run at a time")
    if phase:
        _kubectl("delete", "pod", name)
    _kubectl("create", "-f", "-", stdin=json.dumps(manifest))
    try:
        _wait(name, ("Running", *ENDED), START_SECONDS)
        follow = ["kubectl", "--context", CONTEXT, "-n", "lakehouse", "logs", "-f", name]
        with subprocess.Popen(follow, stdout=subprocess.PIPE, text=True) as log:
            for line in log.stdout or ():
                show(line.rstrip("\n"))
        # the log can break off before the end
        status = _wait(name, ENDED, manifest["spec"]["activeDeadlineSeconds"])
        [container] = status["containerStatuses"]
        end = container["state"]["terminated"]
        if end["exitCode"]:
            show(f"the pod {name} ended with {end['exitCode']}: {end['reason']}")
        return int(end["exitCode"])
    finally:
        _kubectl("delete", "pod", name, "--ignore-not-found")


def main(argv: Sequence[str] | None = None) -> int:
    """Same arguments as lakehouse/spark/main.py."""
    try:
        return run(pod(sys.argv[1:] if argv is None else argv))
    except SubmitError as err:
        print(err, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
