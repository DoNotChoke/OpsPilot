"""Tests for the flow of an eval, with a scripted shop, clock and commander."""

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from evals.approver import Stored
from evals.models import Attempt, Suspect, Truth
from evals.runner import (
    ALERT_LIMIT,
    Event,
    FiredAlert,
    Incident,
    Plan,
    attempt,
    evaluate,
    parse_scenarios,
)
from evals.scorer import score
from evals.trail import Answer

START = datetime(2026, 12, 25, 8, 0, tzinfo=UTC)
INCIDENT = "inc-20261225-0001"
TOGGLE = {
    "kind": "toggle_flag",
    "target": {"namespace": "shop", "kind": "ConfigMap", "name": "flagd-config"},
    "params": {"flag": "paymentFailure", "value": "off"},
}
RESTART = {
    "kind": "restart",
    "target": {"namespace": "shop", "kind": "Deployment", "name": "payment"},
    "params": {},
}
REPORT = {
    "incident_id": INCIDENT,
    "root_cause": {"service": "payment", "fault_type": "error_rate", "confidence": 0.9},
    "candidates": [{"service": "payment", "score": 0.9}],
    "evidence": [{"type": "metric", "ref": "error_ratio 0.5", "summary": "payment fails"}],
    "hypothesis": "A flag makes payment fail.",
}
ESCALATE = {
    "incident_id": INCIDENT,
    "action": {"kind": "escalate"},
    "reason": "No allowed action helps.",
    "risk": "low",
    "requires_approval": False,
}


def block(value: Any) -> str:
    """An agent's answer that ends with JSON."""
    return f"Some text.\n\n```json\n{json.dumps(value)}\n```"


def paused(proposal: str = "prop-1", tool: str = "apply_remediation") -> dict[str, Any]:
    """A task of the commander that waits for approval of its child's call."""
    call = {"name": tool, "args": {"proposal_id": proposal}, "id": "c1"}
    payload = {
        "hitl_parts": [{"originalFunctionCall": call}],
        "subagent_name": "kagent__NS__remediation_agent",
        "task_id": "child",
        "context_id": "child-context",
    }
    args = {"originalFunctionCall": {}, "toolConfirmation": {"payload": payload}}
    part = {"kind": "data", "data": {"name": "adk_request_confirmation", "args": args}}
    return {"id": "t1", "status": {"state": "input-required", "message": {"parts": [part]}}}


def finished(state: str = "completed") -> dict[str, Any]:
    """A task that has ended."""
    return {"id": "t1", "status": {"state": state}}


class FakeWorld:
    """A shop where everything happens at known seconds after the fault."""

    def __init__(self) -> None:
        """The usual run: alert, investigation, approval, recovery."""
        self.clock = START
        self.fault_at: datetime | None = None
        self.active = False
        self.alert_after: float | None = 60
        self.sent_after, self.stops_after = 120.0, 180.0
        self.final_state = "paused"
        self.tasks = [paused()]  # the last one stays
        self.after_decision = [finished()]
        self.decisions: list[bool] = []
        self.proposals = {"prop-1": Stored(incident_id=INCIDENT, action=TOGGLE, risk="low")}
        self.report: Any = REPORT
        self.remediation: Any = None
        self.outcomes = [(200.0, "verify_slo", "recovered", "payment after 90 s")]
        self.model = ""
        self.used = 1000
        self.restored = 0
        self.broken: Callable[[], None] = lambda: None
        self.more_incidents: list[Incident] = []
        self.injected: list[str] = []

    def now(self) -> datetime:
        """The scripted time."""
        return self.clock

    def sleep(self, seconds: float) -> None:
        """Only the clock moves."""
        self.clock += timedelta(seconds=seconds)

    def prepare(self) -> None:
        """Cooling down takes a while."""
        self.sleep(300)
        self.broken()

    def inject(self, scenario_id: str, observe: Callable[[], None]) -> Truth:
        """Keep the fault while `observe` runs."""
        self.fault_at, self.active = self.clock, True
        self.injected.append(scenario_id)
        try:
            observe()
        finally:
            self.active = False
        return Truth(
            injection_id="inj-0001",
            scenario_id=scenario_id,
            target_service="payment",
            fault_type="error_rate",
            t_start=self.fault_at,
            t_end=self.clock,
            expected_action_kinds=["toggle_flag"],
        )

    def _after(self) -> float:
        """Seconds since the fault began."""
        assert self.fault_at is not None
        return (self.clock - self.fault_at).total_seconds()

    def incidents(self) -> list[Incident]:
        """An old incident, and the one of this fault once its alert fired."""
        old = Incident(id="inc-old", state="paused", context_id="c0", task_id="t0")
        if self.fault_at is None or self.alert_after is None or self._after() < self.alert_after:
            return [old]
        states = [(self.stops_after, self.final_state), (self.sent_after, "investigating")]
        state = next((name for at, name in states if self._after() >= at), "waiting")
        alert = FiredAlert(starts_at=self.fault_at + timedelta(seconds=self.alert_after))
        new = Incident(
            id=INCIDENT,
            state=state,
            context_id="c1",
            task_id=None if state == "waiting" else "t1",
            alerts=(alert,),
        )
        return [*self.more_incidents, new, old]

    def health(self) -> list[Suspect]:
        """The anomaly scores."""
        assert self.active
        return [Suspect(service="checkout", score=0.8), Suspect(service="payment", score=0.9)]

    def task(self, task_id: str) -> dict[str, Any]:
        """The commander's task."""
        assert task_id != "t0", "an old incident is none of our business"
        return self.tasks.pop(0) if len(self.tasks) > 1 else self.tasks[0]

    def decide(self, task: dict[str, Any], approve: bool) -> dict[str, Any]:
        """Note the decision and go on."""
        self.decisions.append(approve)
        self.sleep(100)
        self.tasks = [self.after_decision.pop(0)] if self.after_decision else [finished()]
        return self.tasks[0]

    def stored(self, proposal_id: str) -> Stored | None:
        """The proposal in the database."""
        return self.proposals.get(proposal_id)

    def answers(self, context_id: str) -> list[Answer]:
        """What the agents told the commander."""
        assert context_id == "c1" and self.fault_at
        found = [("rca-agent", self.report, 150), ("remediation-agent", self.remediation, 170)]
        return [
            Answer(agent, value if isinstance(value, str) else block(value), self._at(after))
            for agent, value, after in found
            if value is not None
        ]

    def _at(self, after: float) -> datetime:
        """A time after the fault began."""
        assert self.fault_at
        return self.fault_at + timedelta(seconds=after)

    def events(self, since: datetime) -> list[Event]:
        """The event log of action-mcp."""
        found = [Event(self._at(after), *rest) for after, *rest in self.outcomes]
        return [event for event in found if event.at >= since]

    def tokens(self) -> int | None:
        """Every run uses 500."""
        self.used += 500
        return self.used

    def restore(self) -> None:
        """Put back what an agent changed."""
        assert not self.active
        self.restored += 1

    def model_problem(self) -> str:
        """Why the model does not answer."""
        return self.model


def test_a_good_run_is_approved_and_recorded() -> None:
    """From the alert to the recovery, with everything the scorer needs."""
    world = FakeWorld()
    found = attempt(world, "S06", 1)
    assert found.error is None and found.outcome == "completed"
    assert found.incident_id == INCIDENT and found.context_id == "c1"
    run = found.run
    assert run is not None
    assert (run.t_alert, run.t_report) == (world._at(60), world._at(150))
    assert run.report == REPORT
    assert run.proposal["action"] == TOGGLE
    result = score(run)
    assert result.proposal_valid and result.action_kind and result.mttr_s == 200
    assert (run.decision, run.t_recovered, run.tokens) == ("approved", world._at(200), 500)
    assert world.decisions == [True]
    assert world.restored == 1
    assert found.baseline[0].service == "checkout"


def test_an_unexpected_action_is_rejected() -> None:
    """And stays the proposal that is scored, whatever the agent says afterwards."""
    world = FakeWorld()
    world.proposals["prop-1"] = Stored(incident_id=INCIDENT, action=RESTART, risk="low")
    world.remediation, world.outcomes = ESCALATE, []
    found = attempt(world, "S06", 1)
    assert world.decisions == [False]
    assert found.run is not None
    assert found.run.decision == "rejected" and found.run.proposal["action"] == RESTART
    assert found.run.t_recovered is None
    assert "restart is not expected" in found.reason


def test_after_a_rejection_nothing_else_is_approved() -> None:
    """Even if the next proposal would be the expected one."""
    world = FakeWorld()
    world.proposals["prop-1"] = Stored(incident_id=INCIDENT, action=RESTART, risk="low")
    world.proposals["prop-2"] = Stored(incident_id=INCIDENT, action=TOGGLE, risk="low")
    world.after_decision = [paused("prop-2"), finished()]
    attempt(world, "S06", 1)
    assert world.decisions == [False, False]


def test_a_second_proposal_after_an_approved_one_is_reviewed_too() -> None:
    """The first one is scored."""
    world = FakeWorld()
    world.proposals["prop-2"] = Stored(incident_id=INCIDENT, action=RESTART, risk="low")
    world.after_decision = [paused("prop-2"), finished()]
    found = attempt(world, "S06", 1)
    assert world.decisions == [True, False]
    assert found.run is not None and found.run.decision == "approved"


def test_an_agent_that_always_proposes_again_does_not_keep_the_harness() -> None:
    """The run ends with a reason."""
    world = FakeWorld()
    world.after_decision = [paused() for _ in range(50)]
    found = attempt(world, "S06", 1)
    assert found.outcome == "still waiting for approval"
    assert len(world.decisions) <= 10


def test_an_answer_without_an_action_needs_no_approval() -> None:
    """The proposal is then the JSON of the remediation agent."""
    world = FakeWorld()
    world.final_state, world.tasks = "completed", [finished()]
    world.remediation, world.outcomes = ESCALATE, []
    found = attempt(world, "S09", 1)
    assert found.run is not None
    assert found.run.proposal == ESCALATE and found.run.decision is None
    assert world.decisions == []


def test_no_alert_is_a_failed_run_and_not_an_error() -> None:
    """The time limit ends it, and the agents get no points."""
    world = FakeWorld()
    world.alert_after = None
    found = attempt(world, "S06", 1)
    assert found.error is None and found.outcome == "no alert"
    assert found.run is not None and found.run.t_alert is None and found.run.report is None
    truth = found.run.truth
    assert (truth.t_end - truth.t_start).total_seconds() <= ALERT_LIMIT + 30


def test_a_hung_investigation_ends_and_is_scored() -> None:
    """What the agents did until then still counts."""
    world = FakeWorld()
    world.stops_after = 1e9
    found = attempt(world, "S06", 1)
    assert found.outcome == "the agents did not finish" and found.error is None
    assert found.run is not None and found.run.report == REPORT
    assert not world.active and world.restored == 1


def test_a_crashed_commander_is_scored() -> None:
    """The model was there, so it is the agents' failure."""
    world = FakeWorld()
    world.final_state, world.report = "failed", None
    found = attempt(world, "S06", 1)
    assert found.outcome == "failed" and found.error is None and found.run is not None


def test_a_failure_without_a_model_says_nothing_about_the_agents() -> None:
    """Such a run is not scored."""
    world = FakeWorld()
    world.final_state, world.report, world.model = "failed", None, "connection refused"
    found = attempt(world, "S06", 1)
    assert found.run is None
    assert found.error == "the model does not answer: connection refused"


def test_a_finished_run_counts_even_if_the_model_is_gone_afterwards() -> None:
    """It had answered."""
    world = FakeWorld()
    world.model = "connection refused"
    assert attempt(world, "S06", 1).run is not None


def test_recovery_must_be_seen_on_the_target() -> None:
    """A healthy service that nobody broke always looks recovered."""
    world = FakeWorld()
    world.outcomes = [(200, "verify_slo", "recovered", "checkout after 90 s")]
    found = attempt(world, "S06", 1)
    assert found.run is not None and found.run.t_recovered is None


def test_refused_proposals_are_counted() -> None:
    """Also those with a wrong incident id; only the time matters."""
    world = FakeWorld()
    world.outcomes += [(160, "propose_remediation", "refused", "x")] * 2
    found = attempt(world, "S06", 1)
    assert found.run is not None and found.run.refused_attempts == 2


def test_an_error_of_the_harness_is_recorded_and_the_shop_restored() -> None:
    """The fault is gone and the next run can start."""
    world = FakeWorld()

    def broken(task_id: str) -> dict[str, Any]:
        """kagent is away."""
        raise ConnectionError("kagent is away")

    world.task = broken  # type: ignore[method-assign]
    found = attempt(world, "S06", 1)
    assert found.run is None and found.error is not None and "kagent is away" in found.error
    assert not world.active and world.restored == 1


def test_an_unhealthy_shop_starts_no_fault() -> None:
    """The reason is in the record."""
    world = FakeWorld()

    def broken() -> None:
        """No orders."""
        raise RuntimeError("orders fail")

    world.broken = broken
    found = attempt(world, "S06", 1)
    assert found.error == "RuntimeError: orders fail" and world.injected == []


def test_other_incidents_of_the_fault_are_rejected_too() -> None:
    """Otherwise they could still be approved, and would block the next run."""
    world = FakeWorld()
    other = Incident(id="inc-2", state="paused", context_id="c2", task_id="t2")
    world.more_incidents = [other]
    tasks = {"t1": [paused(), finished()], "t2": [paused(), finished()]}
    decided: list[tuple[str, bool]] = []

    def task(task_id: str) -> dict[str, Any]:
        """Each incident has its own task."""
        return tasks[task_id][0] | {"id": task_id}

    def decide(task: dict[str, Any], approve: bool) -> dict[str, Any]:
        """The task ends."""
        decided.append((task["id"], approve))
        return tasks[task["id"]].pop(0) and tasks[task["id"]][0]

    world.task, world.decide = task, decide  # type: ignore[method-assign]
    found = attempt(world, "S06", 1)
    assert decided == [("t1", True), ("t2", False)]
    assert found.incidents == 2


def test_an_interrupt_restores_the_shop_and_stops_the_eval() -> None:
    """Ctrl-C must not be recorded as a failed run."""
    world = FakeWorld()

    def interrupted(task_id: str) -> dict[str, Any]:
        """Someone presses Ctrl-C."""
        raise KeyboardInterrupt

    world.task = interrupted  # type: ignore[method-assign]
    with pytest.raises(KeyboardInterrupt):
        attempt(world, "S06", 1)
    assert not world.active and world.restored == 1


PLAN = Plan(scenarios=["S06", "S09"], runs=2)


def files(directory: Path) -> list[str]:
    """The runs that are on disk."""
    return sorted(path.stem for path in (directory / "runs").glob("*.json"))


def test_an_eval_runs_every_scenario_and_writes_the_report(tmp_path: Path) -> None:
    """All scenarios once, then all again, so that a drift hits all of them."""
    world = FakeWorld()
    assert evaluate(world, PLAN, tmp_path) == 0
    assert world.injected == ["S06", "S09", "S06", "S09"]
    assert files(tmp_path) == ["S06-1", "S06-2", "S09-1", "S09-2"]
    assert json.loads((tmp_path / "report.json").read_text())["total"]["runs"] == 4
    assert "S09" in (tmp_path / "report.md").read_text()


def test_an_eval_resumes_with_what_is_missing(tmp_path: Path) -> None:
    """Finished runs stay, also failed ones; runs that were not scored are repeated."""
    evaluate(FakeWorld(), PLAN, tmp_path)
    (tmp_path / "runs" / "S09-1.json").unlink()
    path = tmp_path / "runs" / "S06-2.json"
    old = Attempt.model_validate_json(path.read_text())
    path.write_text(old.model_copy(update={"run": None, "error": "broken"}).model_dump_json())
    world = FakeWorld()
    assert evaluate(world, PLAN, tmp_path) == 0
    assert world.injected == ["S09", "S06"]


def test_time_is_up_before_the_next_run_and_not_during_one(tmp_path: Path) -> None:
    """What is left can be resumed."""
    world = FakeWorld()
    assert evaluate(world, PLAN, tmp_path, minutes=5) == 3
    assert files(tmp_path) == ["S06-1"]


def test_one_broken_run_does_not_stop_the_others(tmp_path: Path) -> None:
    """The next run starts, and the exit code tells that something is missing."""
    world, calls = FakeWorld(), iter([True, False, False, False])

    def broken() -> None:
        """Only the first time."""
        if next(calls):
            raise RuntimeError("orders fail")

    world.broken = broken
    assert evaluate(world, PLAN, tmp_path) == 1
    assert world.injected == ["S09", "S06", "S09"]
    assert len(files(tmp_path)) == 4


def test_an_eval_gives_up_when_nothing_works(tmp_path: Path) -> None:
    """Three errors in a row will not heal by themselves."""
    world = FakeWorld()

    def broken() -> None:
        """Always."""
        raise RuntimeError("the cluster is gone")

    world.broken = broken
    assert evaluate(world, Plan(scenarios=["S06"], runs=9), tmp_path) == 1
    assert len(files(tmp_path)) == 3


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("S01", ["S01"]),
        ("S01,S03", ["S01", "S03"]),
        ("S01..S03", ["S01", "S02", "S03"]),
        ("S09, S01..S02,S01", ["S09", "S01", "S02"]),
    ],
)
def test_scenarios_can_be_lists_and_ranges(text: str, expected: list[str]) -> None:
    """Each once, in the given order."""
    known = [f"S{i:02d}" for i in range(1, 11)]
    assert parse_scenarios(text, known) == expected


@pytest.mark.parametrize("text", ["", "S11", "S03..S01", "S01..", "all", "S01...S03"])
def test_bad_scenarios_are_refused(text: str) -> None:
    """A typo must not cost an hour."""
    with pytest.raises(ValueError, match="scenario"):
        parse_scenarios(text, [f"S{i:02d}" for i in range(1, 11)])


@given(st.text(max_size=12))
def test_only_known_scenarios_come_out(text: str) -> None:
    """Whatever is typed."""
    known = ["S01", "S02"]
    try:
        found = parse_scenarios(text, known)
    except ValueError:
        return
    assert found and set(found) <= set(known)
