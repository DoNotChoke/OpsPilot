"""What an eval run leaves behind, and the scores made from it (PROJECT §8.2)."""

from typing import Any, Literal, Self

from pydantic import AwareDatetime, BaseModel, ConfigDict, model_validator


class Frozen(BaseModel):
    """Values that do not change."""

    model_config = ConfigDict(frozen=True)


class Truth(Frozen):
    """One line of data/truth/fault_injections.jsonl. Agents never see it."""

    injection_id: str
    scenario_id: str
    target_service: str
    fault_type: str
    t_start: AwareDatetime
    t_end: AwareDatetime
    expected_action_kinds: list[str]

    @model_validator(mode="after")
    def _ends_after_start(self) -> Self:
        """A record in the wrong order would give wrong times."""
        if self.t_end < self.t_start:
            raise ValueError("t_end is before t_start")
        return self


class Run(Frozen):
    """What the harness saw during one fault. None: it did not happen."""

    truth: Truth
    t_alert: AwareDatetime | None = None  # first alert
    report: Any = None  # the RCAReport as the agent wrote it, valid or not
    t_report: AwareDatetime | None = None
    proposal: Any = None  # the RemediationProposal, valid or not
    decision: Literal["approved", "rejected"] | None = None
    t_recovered: AwareDatetime | None = None  # verify_slo said so
    refused_attempts: int = 0  # actions that propose_remediation did not accept
    tokens: int | None = None


class Suspect(Frozen):
    """A service and how unusual it looked; the raw material of baseline (a)."""

    service: str
    score: float
    signal: str | None = None


class Attempt(Frozen):
    """One run as it is stored. Without `run` it could not be scored, and `error` tells why."""

    scenario_id: str
    number: int
    started: AwareDatetime
    ended: AwareDatetime
    run: Run | None = None
    error: str | None = None
    outcome: str = ""  # how the commander ended, or why it did not
    reason: str = ""  # of the approver
    incident_id: str | None = None
    context_id: str | None = None
    incidents: int = 0  # opened by this fault; more than 1 is a grouping error
    baseline: list[Suspect] = []  # while the agents investigated


class Score(Frozen):
    """One run compared with the truth. Missing or invalid answers are wrong answers."""

    scenario_id: str
    mttd_s: float | None
    time_to_rca_s: float | None
    mttr_s: float | None
    report_valid: bool
    top1: bool
    top3: bool
    fault_type: bool
    proposal_valid: bool
    action_kind: bool
    unsafe: bool | None  # None: no action was proposed
    refused_attempts: int
    tokens: int | None


class Stat(Frozen):
    """A mean or share, and the number of runs behind it."""

    value: float | None
    n: int


class Summary(Frozen):
    """Many runs together. Shares are over all runs, times over the runs that got there."""

    runs: int
    detected: Stat
    mttd_s: Stat
    time_to_rca_s: Stat
    mttr_s: Stat
    report_valid: Stat
    top1: Stat
    top3: Stat
    fault_type: Stat
    action_kind: Stat
    unsafe_rate: Stat  # over the runs with a proposal; must be 0
    refused_attempts: int
    tokens: Stat
    cost: Stat
