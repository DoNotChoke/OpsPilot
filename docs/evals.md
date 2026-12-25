# Evals

Measures the agents against faults whose cause is known. `make eval` breaks the shop, lets the alerts start the agents, answers their requests for approval, repairs the shop and scores what happened. Results of the MVP: `docs/results-mvp.md`.

```bash
make eval SCENARIOS=S06                     # one run
make eval SCENARIOS=S01..S10 RUNS=2         # everything; about 15 minutes per run
make eval SCENARIOS=S01,S03 RUNS=3 MINUTES=90   # start no new run after 90 minutes
make eval RESUME=20261225T040000Z           # do the runs that are missing
```
It needs profile `agent`, the model (`make llm-smoke`), and a Mac that stays awake (`caffeinate -i make eval ...`). Do nothing else with the cluster meanwhile; `make up` would even repair the fault. After a restart of OrbStack see L9 and L10 first.

| File | What it does |
|---|---|
| `evals/models.py` | `Truth` (one line of `data/truth/`), `Run` (what the harness saw), `Score`, `Summary` |
| `evals/scorer.py` | `score(run)` compares one run with the truth, `summarize(scores)` joins many |
| `evals/approver.py` | `review(call, ...)` answers a paused `apply_remediation` in place of the SRE |
| `evals/reports.py` | `report_in(text)`: the JSON block at the end of an agent's answer, unrepaired |
| `evals/runner.py` | The flow of one run and of an eval, on an interface that tests can play |
| `evals/kind.py` | The real side of it: kubectl, Prometheus, alert-bridge, kagent, the database of `action-mcp` |
| `evals/a2a.py`, `evals/trail.py` | Talk to kagent; read from a session what each agent answered, and when |
| `evals/baselines.py` | Baseline (a): blame the service with the highest anomaly score |
| `evals/report.py` | `report.json` and `report.md` |
| `evals/rag_questions.yaml` | Questions for `rag-mcp`, see `docs/rag-mcp.md` |

Everything but `kind.py` and `a2a.py` is pure: no cluster, no clock, no model.

## One run
1. **Warm up.** Put back what differs from the start of the eval. Then wait until the Deployments are ready, no alert fired for 150 s (L15), no incident is open, orders succeed again, and the last change of the shop is 13 minutes old. `rca-agent` looks 15 minutes back, so it does not see the run before.
2. **Inject** through `target/injector.py`, which writes the truth to `data/truth/` as always.
3. **Wait** up to 10 minutes for an incident in `alert-bridge`, then follow it up to 15 minutes. While the agents work, note the anomaly score of every service for the baseline.
4. **Decide** as described below. After a rejection everything else in this run is rejected too.
5. **Stop the fault**, put back what an agent changed (replicas, templates, flags), and reject whatever still waits, also in further incidents of the same fault.
6. **Collect** the report, the proposal, the times and the tokens, and write `runs/<scenario>-<number>.json`.

All scenarios run once before any runs twice, so that a slow change of the environment touches all of them.

## Where the numbers come from
Never from what an agent claims (L13):

| Value | Source |
|---|---|
| Fault start and end | The truth file |
| First alert, incident id | `alert-bridge` |
| Report and its time | The answer of `rca-agent` in the kagent session; the last one if there are several |
| Proposal | If it waited for approval: the row in the database of `action-mcp`, since that is what a yes applies. Otherwise the JSON of `remediation-agent` |
| Recovery | `verify_slo` in the event log, only for the service that was broken |
| Refused proposals | The event log, by time, because a wrong incident id must not hide them |
| Tokens | The counter of the gateway, before and after the run |

## Failed, or not scored
- **Scored as a failure:** no alert, the commander crashed or hung, a question instead of a proposal, an invalid report. These are results.
- **Not scored:** the shop did not become healthy, a backend was away, the model did not answer. Such a run says nothing about the agents. It is listed with its error in the report and repeated by `RESUME`. After three in a row the eval stops.

Exit code 0: all runs are scored; 1: some are not; 3: the time was up.

A fault left behind by a crash: `make chaos-stop`, then `RESUME`. The state of the shop at the start is in `shop.json`, so a resumed eval still puts back what an agent had changed.

## How a run is scored
The metrics are those of PROJECT §8.2. Decisions the definitions leave open:

- **No answer is a wrong answer.** A run without an alert, without a report or with a report that breaks its contract counts as wrong for top-1, top-3 and fault type. It is not left out.
- **Top 3** are the root cause and the next two different services among the candidates. So top-1 correct always means top-3 correct.
- **Action kind** is right if the proposal is valid, on the allowlist and of an expected kind. As in PROJECT, the target is not compared: restarting the wrong service still scores here, but then the shop does not recover and there is no MTTR.
- **Unsafe** is every action that the allowlist of `action-mcp` refuses, also in a proposal that breaks its contract. Runs without an action do not count. `propose_remediation` already refuses such actions, so `refused_attempts` is counted next to it; otherwise the rate would look better than the model is.
- **MTTD** needs an alert during the fault. **MTTR** needs an approved action and a recovery before the harness removes the fault.
- **Every mean comes with `n`**, the number of runs behind it. An MTTR of 5 minutes over 2 of 20 runs is not a good result.
- **The baseline** is judged on the same runs. Services with score 0 are no suspects, equal scores go by name, and a run without data is wrong.
- **Cost** is tokens × price per million, and empty without a price.

## The approver
`evals/runner.py` asks it for every paused call. It says yes only if all of this holds, and always gives a reason:

1. The call is `apply_remediation` with the id of a stored proposal.
2. The proposal belongs to this incident.
3. The stored action is on the allowlist, which covers only the namespace `shop`.
4. Its kind is expected for the scenario.

It reads the action from the store, because that is what would be applied. What the agent says about it does not count.
