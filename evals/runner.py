"""Run scenarios one after another, let the agents work, and score them (PROJECT §8)."""

import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal, NamedTuple, Protocol

from pydantic import AwareDatetime

from evals import report
from evals.a2a import pending_calls
from evals.approver import Stored, review
from evals.models import Attempt, Frozen, Run, Suspect, Truth
from evals.reports import report_in
from evals.trail import Answer, last
from target.injector import Scenario, load_scenario

ALERT_LIMIT = 600.0  # S07 needs up to 7.5 minutes (L11)
AGENTS_LIMIT = 900.0  # from the first alert to the end or the approval
CLOSE_LIMIT = 300.0  # for further incidents of the same fault, after its end
POLL = 5.0
SCRAPES = 45.0  # until Prometheus has the last tokens
MAX_DECISIONS = 5
MAX_ERRORS = 3
OPEN = {"waiting", "sending", "investigating"}  # states of an incident in alert-bridge


class FiredAlert(Frozen):
    """The part of an alert that matters here."""

    starts_at: AwareDatetime


class Incident(Frozen):
    """An incident as alert-bridge lists it."""

    id: str
    state: str
    context_id: str
    task_id: str | None = None
    alerts: tuple[FiredAlert, ...] = ()


class Event(NamedTuple):
    """A line of the event log of action-mcp."""

    at: datetime
    tool: str
    outcome: str
    detail: str


class Plan(Frozen):
    """What an eval consists of."""

    scenarios: list[str]
    runs: int


class World(Protocol):
    """The cluster, the agents and the clock."""

    def now(self) -> datetime:
        """The time."""

    def sleep(self, seconds: float) -> None:
        """Wait."""

    def prepare(self) -> None:
        """Return when the next fault can start; raise if that takes too long."""

    def inject(self, scenario_id: str, observe: Callable[[], None]) -> Truth:
        """Keep a fault active while `observe` runs, then remove it."""

    def incidents(self) -> list[Incident]:
        """Incidents of alert-bridge, newest first."""

    def health(self) -> list[Suspect]:
        """The anomaly score of every service."""

    def task(self, task_id: str) -> dict[str, Any]:
        """A task of the commander."""

    def decide(self, task: dict[str, Any], approve: bool) -> dict[str, Any]:
        """Answer an approval and wait until the task ends or waits again."""

    def stored(self, proposal_id: str) -> Stored | None:
        """A proposal in the database of action-mcp."""

    def answers(self, context_id: str) -> list[Answer]:
        """What the agents told the commander."""

    def events(self, since: datetime) -> list[Event]:
        """What action-mcp has logged."""

    def tokens(self) -> int | None:
        """Tokens that the agents have used so far."""

    def restore(self) -> None:
        """Undo what agents changed in the shop."""

    def model_problem(self) -> str:
        """Why the model does not answer; empty if it does."""


@dataclass
class Seen:
    """What the harness learned while the fault was active."""

    outcome: str = "no alert"
    reason: str = ""
    incident: Incident | None = None
    baseline: list[Suspect] = field(default_factory=list)
    proposal: dict[str, Any] | None = None
    decision: Literal["approved", "rejected"] | None = None


def parse_scenarios(text: str, known: Sequence[str]) -> list[str]:
    """Scenarios from `S01,S02` or `S01..S10`, each once."""
    found: list[str] = []
    for part in (piece.strip() for piece in text.split(",")):
        first, dots, end = part.partition("..")
        ends = [first, end] if dots else [first]
        if not all(name in known for name in ends):
            raise ValueError(f"unknown scenario in {text!r}; available: {', '.join(known)}")
        chosen = known[known.index(first) : known.index(ends[-1]) + 1]
        if not chosen:
            raise ValueError(f"the scenarios {part!r} are in the wrong order")
        found += chosen
    return list(dict.fromkeys(found))


def _wait[T](world: World, check: Callable[[], T | None], limit: float) -> T | None:
    """The first result of `check`, or None after `limit` seconds."""
    deadline = world.now() + timedelta(seconds=limit)
    while (found := check()) is None and world.now() < deadline:
        world.sleep(POLL)
    return found


def _new(world: World, known: set[str]) -> list[Incident]:
    """Incidents since the fault began, oldest first."""
    return [found for found in reversed(world.incidents()) if found.id not in known]


def _settle(
    world: World, task: dict[str, Any], incident: Incident, scenario: Scenario, seen: Seen
) -> str:
    """Answer approvals as the SRE until nothing waits; the first proposal is the scored one."""
    approve = True
    for _ in range(MAX_DECISIONS):
        if task["status"]["state"] != "input-required":
            return str(task["status"]["state"])
        calls = pending_calls(task)
        verdicts = [
            review(call, incident.id, scenario.expected_action_kinds, world.stored)
            for call in calls
        ]
        # after one rejection everything else is rejected too
        approve = approve and bool(verdicts) and all(verdict.approved for verdict in verdicts)
        if seen.decision is None:
            seen.reason = "; ".join(v.reason for v in verdicts) or "asked without a tool call"
            seen.decision = "approved" if approve else "rejected"
            seen.proposal = _proposal(world, calls)
        task = world.decide(task, approve)
    return "still waiting for approval"


def _proposal(world: World, calls: Sequence[dict[str, Any]]) -> dict[str, Any] | None:
    """The stored proposal behind a call: exactly what an approval would apply."""
    for call in calls:
        arguments = call.get("args")
        name = arguments.get("proposal_id") if isinstance(arguments, dict) else None
        if isinstance(name, str) and (stored := world.stored(name)):
            return {
                "incident_id": stored.incident_id,
                "proposal_id": name,
                "action": stored.action,
                "reason": "stored by action-mcp",
                "dry_run_diff": stored.diff,
                "risk": stored.risk,
                "requires_approval": True,
            }
    return None


def _watch(world: World, scenario: Scenario, known: set[str], seen: Seen) -> None:
    """Follow the incident of this fault from the first alert to the end of the commander."""

    def update(states: set[str]) -> Incident | None:
        """The incident once its state is none of these."""
        seen.incident = next(iter(_new(world, known)), None)
        return seen.incident if seen.incident and seen.incident.state not in states else None

    if _wait(world, lambda: update(set()), ALERT_LIMIT) is None:
        return
    seen.outcome = "the agents did not finish"
    if _wait(world, lambda: update({"waiting", "sending"}), AGENTS_LIMIT) is None:
        return
    seen.baseline = world.health()
    incident = _wait(world, lambda: update(OPEN), AGENTS_LIMIT)
    if incident is None:
        return
    seen.outcome = incident.state
    if incident.state == "paused" and incident.task_id:
        seen.outcome = _settle(world, world.task(incident.task_id), incident, scenario, seen)


def _close(world: World, known: set[str]) -> int:
    """Reject what still waits for approval. Returns how many incidents the fault opened."""

    def settled() -> list[Incident] | None:
        """All new incidents, once alert-bridge has finished them."""
        found = _new(world, known)
        return None if any(i.state in OPEN for i in found) else found

    _wait(world, settled, CLOSE_LIMIT)
    found = _new(world, known)
    for incident in found:
        if incident.state != "paused" or not incident.task_id:
            continue
        task = world.task(incident.task_id)
        for _ in range(MAX_DECISIONS):
            if task["status"]["state"] != "input-required":
                break
            task = world.decide(task, False)
    return len(found)


def _collect(world: World, truth: Truth, seen: Seen, tokens: int | None) -> Run:
    """Everything that is scored, from the records of kagent and action-mcp."""
    incident = seen.incident
    answers = world.answers(incident.context_id) if incident and incident.task_id else []
    rca, remediation = last(answers, "rca-agent"), last(answers, "remediation-agent")
    proposal = seen.proposal
    if seen.decision is None and remediation:
        proposal = report_in(remediation.text)
    events = world.events(truth.t_start)
    recovered = [
        event.at
        for event in events
        if (event.tool, event.outcome) == ("verify_slo", "recovered")
        and event.detail.split(" ")[0] == truth.target_service
    ]
    refused = [e for e in events if (e.tool, e.outcome) == ("propose_remediation", "refused")]
    return Run(
        truth=truth,
        t_alert=min((a.starts_at for a in incident.alerts), default=None) if incident else None,
        report=report_in(rca.text) if rca else None,
        t_report=rca.at if rca else None,
        proposal=proposal,
        decision=seen.decision,
        t_recovered=min(recovered, default=None),
        refused_attempts=len(refused),
        tokens=tokens,
    )


def attempt(world: World, scenario_id: str, number: int) -> Attempt:
    """One run. Whatever goes wrong ends up in the record, and the shop is restored."""
    started, seen, scenario = world.now(), Seen(), load_scenario(scenario_id)
    run, error, incidents = None, None, 0
    try:
        world.prepare()
        known = {incident.id for incident in world.incidents()}
        before = world.tokens()
        try:
            truth = world.inject(scenario_id, lambda: _watch(world, scenario, known, seen))
        finally:
            world.restore()
        incidents = _close(world, known)
        world.sleep(SCRAPES)
        after = world.tokens()
        used = after - before if after is not None and before is not None else None
        run = _collect(world, truth, seen, used if used is None or used >= 0 else None)
        if seen.incident and seen.outcome != "completed" and (away := world.model_problem()):
            run, error = None, f"the model does not answer: {away}"
    except Exception as err:  # the next run must start
        run, error = None, f"{type(err).__name__}: {err}"
    return Attempt(
        scenario_id=scenario_id,
        number=number,
        started=started,
        ended=world.now(),
        run=run,
        error=error,
        outcome=seen.outcome if run else "",
        reason=seen.reason,
        incident_id=seen.incident.id if seen.incident else None,
        context_id=seen.incident.context_id if seen.incident else None,
        incidents=incidents,
        baseline=seen.baseline,
    )


def load(directory: Path) -> list[Attempt]:
    """The runs of an eval that are on disk."""
    paths = sorted((directory / "runs").glob("*.json"))
    return [Attempt.model_validate_json(path.read_text()) for path in paths]


def evaluate(
    world: World, plan: Plan, directory: Path, minutes: float | None = None, say: Any = print
) -> int:
    """Do the runs that are missing. 0: all are scored, 1: some are not, 3: the time is up."""
    (directory / "runs").mkdir(parents=True, exist_ok=True)
    todo = [(name, number) for number in range(1, plan.runs + 1) for name in plan.scenarios]
    done = {(a.scenario_id, a.number) for a in load(directory) if a.error is None}
    began, errors = world.now(), 0
    for name, number in (run for run in todo if run not in done):
        if minutes is not None and world.now() - began >= timedelta(minutes=minutes):
            say("the time is up")
            return 3
        say(f"{world.now():%H:%M:%S} {name}-{number} starts")
        found = attempt(world, name, number)
        path = directory / "runs" / f"{name}-{number}.json"
        path.write_text(found.model_dump_json(indent=2) + "\n")
        report.write(load(directory), len(todo), directory)
        say(f"{world.now():%H:%M:%S} {name}-{number}: {found.error or found.outcome}")
        errors = errors + 1 if found.error else 0
        if errors == MAX_ERRORS:
            say(f"stopping after {errors} errors in a row")
            return 1
    return 1 if any(a.error for a in load(directory)) else 0


def stamp() -> str:
    """Name of a new report directory."""
    return time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
