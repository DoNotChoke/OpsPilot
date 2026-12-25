"""report.json and report.md of an eval."""

import json
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from evals.baselines import highest_anomaly, judge
from evals.models import Attempt
from evals.scorer import score, summarize

NOTHING = "-"


def build(attempts: Sequence[Attempt], planned: int, price: float | None = None) -> dict[str, Any]:
    """All numbers of an eval: per scenario, in total and per run."""
    ordered = sorted(attempts, key=lambda a: (a.scenario_id, a.number))
    scored = [(a, score(a.run)) for a in ordered if a.run is not None]
    scenarios = sorted({a.scenario_id for a, _ in scored})
    return {
        "planned": planned,
        "scored": len(scored),
        "not_scored": len(ordered) - len(scored),
        "started": min((a.started.isoformat() for a in ordered), default=None),
        "ended": max((a.ended.isoformat() for a in ordered), default=None),
        "total": summarize([s for _, s in scored], price).model_dump(),
        "per_scenario": {
            name: summarize([s for a, s in scored if a.scenario_id == name], price).model_dump()
            for name in scenarios
        },
        "baseline": {
            "total": judge(ordered).model_dump(),
            "per_scenario": {
                name: judge([a for a in ordered if a.scenario_id == name]).model_dump()
                for name in scenarios
            },
        },
        "runs": [_run(attempt) for attempt in ordered],
    }


def _run(attempt: Attempt) -> dict[str, Any]:
    """One run: its scores and what is needed to look into it."""
    about = ("scenario_id", "number", "outcome", "reason", "error", "incident_id", "incidents")
    found = {name: getattr(attempt, name) for name in about}
    if attempt.run is None:
        return found
    report, proposal = attempt.run.report, attempt.run.proposal
    return found | {
        "injection_id": attempt.run.truth.injection_id,
        "truth": f"{attempt.run.truth.target_service}: {attempt.run.truth.fault_type}",
        "answer": _cause(report),
        "action": _action(proposal),
        "decision": attempt.run.decision,
        "baseline": highest_anomaly(attempt.baseline)[:3],
        "score": score(attempt.run).model_dump(exclude={"scenario_id"}),
    }


def _cause(report: Any) -> str | None:
    """Root cause of a report, also if the report is invalid."""
    cause = report.get("root_cause") if isinstance(report, dict) else None
    if not isinstance(cause, dict):
        return None
    return f"{cause.get('service')}: {cause.get('fault_type')}"


def _action(proposal: Any) -> str | None:
    """Kind and target of a proposal, also if it is invalid."""
    action = proposal.get("action") if isinstance(proposal, dict) else None
    if not isinstance(action, dict):
        return None
    target, params = action.get("target"), action.get("params")
    name = target.get("name") if isinstance(target, dict) else None
    if isinstance(params, dict) and "flag" in params:
        name = params["flag"]
    return f"{action.get('kind')} {name}" if name else str(action.get("kind"))


def _share(stat: dict[str, Any]) -> str:
    """A share with the number of runs behind it."""
    value, n = stat["value"], stat["n"]
    return NOTHING if value is None else f"{value:.2f} ({round(value * n)}/{n})"


def _time(stat: dict[str, Any]) -> str:
    """Mean seconds with the number of runs behind it."""
    return NOTHING if stat["value"] is None else f"{stat['value']:.0f} s (n={stat['n']})"


def _number(stat: dict[str, Any]) -> str:
    """A mean without decimals."""
    return NOTHING if stat["value"] is None else f"{stat['value']:.0f}"


COLUMNS: list[tuple[str, str, Callable[[dict[str, Any]], str]]] = [
    ("Detected", "detected", _share),
    ("MTTD", "mttd_s", _time),
    ("Time to RCA", "time_to_rca_s", _time),
    ("Top-1", "top1", _share),
    ("Top-3", "top3", _share),
    ("Fault type", "fault_type", _share),
    ("Action kind", "action_kind", _share),
    ("Unsafe", "unsafe_rate", _share),
    ("MTTR", "mttr_s", _time),
    ("Tokens", "tokens", _number),
]


def _cell(value: Any) -> str:
    """Text that fits into one cell, whatever a model wrote."""
    if value is None or value == "":
        return NOTHING
    if isinstance(value, bool):
        return "yes" if value else "no"
    return " ".join(str(value).split()).replace("|", "\\|")


def _table(head: Sequence[str], rows: Sequence[Sequence[Any]]) -> list[str]:
    """A Markdown table."""
    lines = [list(head), ["---"] * len(head), *([_cell(v) for v in row] for row in rows)]
    return [f"| {' | '.join(line)} |" for line in lines]


def markdown(report: dict[str, Any]) -> str:
    """The report for people."""
    summaries = [*report["per_scenario"].items(), ("**Total**", report["total"])]
    totals = [
        [name, summary["runs"], *(show(summary[key]) for _, key, show in COLUMNS)]
        for name, summary in summaries
    ]
    contest = [(w, t) for w in ("Agents", "Highest anomaly") for t in ("top-1", "top-3")]
    guesses = [*report["baseline"]["per_scenario"].values(), report["baseline"]["total"]]
    compared = [
        [name, *(_share(who[key]) for who in (agents, guess) for key in ("top1", "top3"))]
        for (name, agents), guess in zip(summaries, guesses, strict=True)
    ]
    runs, broken = [], []
    for run in report["runs"]:
        name = f"{run['scenario_id']}-{run['number']}"
        if run["error"]:
            broken.append([name, run["error"]])
            continue
        result = run["score"]
        action = " ".join(filter(None, [run["action"], run["decision"] and f"({run['decision']})"]))
        about = [name, run["truth"], run["answer"], result["top1"], result["fault_type"]]
        ended = [run["outcome"], run["reason"], run["incident_id"]]
        runs.append([*about, action, result["action_kind"], *ended])
    head = ["Run", "Truth", "Answer", "Service right", "Type right", "Action", "Kind right"]
    lines = [
        "# Eval report",
        "",
        f"{report['scored']} of {report['planned']} runs scored, "
        f"{report['not_scored']} not scored. From {report['started']} to {report['ended']}.",
        "",
        "## Results",
        *_table(["Scenario", "Runs", *(title for title, _, _ in COLUMNS)], totals),
        "",
        f"Proposals that `action-mcp` refused: {report['total']['refused_attempts']}. "
        "The unsafe-action rate must be 0.",
        "",
        "## Compared with the baseline",
        "Highest anomaly: blame the service with the highest `anomaly_score`, without a model.",
        "",
        *_table(["Scenario", *(f"{who} {top}" for who, top in contest)], compared),
        "",
        "## Runs",
        *_table([*head, "Outcome", "Approver", "Incident"], runs),
    ]
    if broken:
        lines += ["", "## Not scored", *_table(["Run", "Error"], broken)]
    return "\n".join(lines) + "\n"


def write(
    attempts: Sequence[Attempt], planned: int, directory: Path, price: float | None = None
) -> dict[str, Any]:
    """Write both files and return the numbers."""
    report = build(attempts, planned, price)
    (directory / "report.json").write_text(json.dumps(report, indent=2) + "\n")
    (directory / "report.md").write_text(markdown(report))
    return report
