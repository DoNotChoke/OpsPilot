"""`make eval`: run the harness on kind."""

import argparse
import signal
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

from evals.kind import Kind
from evals.runner import Plan, evaluate, parse_scenarios, stamp
from target.injector import CONTEXT, SCENARIOS

REPORTS = Path(__file__).resolve().parent / "reports"


def _terminate(signum: int, frame: object) -> None:
    """Turn SIGTERM into an exception so that the fault is removed."""
    raise SystemExit(128 + signum)


def open_eval(scenarios: str, runs: int, resume: str) -> tuple[Plan, Path]:
    """Start a new eval, or find the plan of an old one."""
    if resume:
        directory = REPORTS / resume
        return Plan.model_validate_json((directory / "plan.json").read_text()), directory
    known = sorted(path.stem for path in SCENARIOS.glob("*.yaml"))
    plan = Plan(scenarios=parse_scenarios(scenarios, known), runs=runs)
    directory = REPORTS / stamp()
    directory.mkdir(parents=True)
    (directory / "plan.json").write_text(plan.model_dump_json() + "\n")
    return plan, directory


def main(argv: Sequence[str] | None = None) -> int:
    """Exit code 0: all runs are scored, 1: some are not, 2: wrong usage, 3: the time is up."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenarios", default="", help="S01,S02 or S01..S10")
    parser.add_argument("--runs", type=int, default=1, help="runs per scenario")
    parser.add_argument("--resume", default="", help="name of a directory in evals/reports/")
    parser.add_argument("--minutes", type=float, help="start no new run after this time")
    args = parser.parse_args(argv)
    signal.signal(signal.SIGTERM, _terminate)
    command = ["kubectl", "config", "current-context"]
    context = subprocess.run(command, capture_output=True, text=True).stdout.strip()
    if context != CONTEXT:
        print(f"current kube context is {context}, expected {CONTEXT}; stopping", file=sys.stderr)
        return 2
    try:
        plan, directory = open_eval(args.scenarios, args.runs, args.resume)
    except (ValueError, FileNotFoundError) as err:
        print(err, file=sys.stderr)
        return 2
    print(f"{len(plan.scenarios) * plan.runs} runs; results in {directory}", flush=True)
    again = f"continue with: make eval RESUME={directory.name}"
    try:
        with Kind(directory) as world:
            code = evaluate(world, plan, directory, args.minutes, lambda t: print(t, flush=True))
    except (KeyboardInterrupt, SystemExit):
        print(f"interrupted; {again}", file=sys.stderr)
        return 130
    if code:
        print(again)
    return code


if __name__ == "__main__":
    sys.exit(main())
