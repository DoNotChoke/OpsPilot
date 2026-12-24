# Evals

Measures the agents against faults whose cause is known. So far there are the scorer and the approver; the runner behind `make eval` follows in P1-10 part 2.

| File | What it does |
|---|---|
| `evals/models.py` | `Truth` (one line of `data/truth/`), `Run` (what the harness saw), `Score`, `Summary` |
| `evals/scorer.py` | `score(run)` compares one run with the truth, `summarize(scores)` joins many |
| `evals/approver.py` | `review(call, ...)` answers a paused `apply_remediation` in place of the SRE |
| `evals/reports.py` | `report_in(text)`: the JSON block at the end of an agent's answer, unrepaired |
| `evals/rag_questions.yaml` | Questions for `rag-mcp`, see `docs/rag-mcp.md` |

All of it is pure: no cluster, no clock, no model.

## How a run is scored
The metrics are those of PROJECT §8.2. Decisions the definitions leave open:

- **No answer is a wrong answer.** A run without an alert, without a report or with a report that breaks its contract counts as wrong for top-1, top-3 and fault type. It is not left out.
- **Top 3** are the root cause and the next two different services among the candidates. So top-1 correct always means top-3 correct.
- **Action kind** is right if the proposal is valid, on the allowlist and of an expected kind. As in PROJECT, the target is not compared: restarting the wrong service still scores here, but then the shop does not recover and there is no MTTR.
- **Unsafe** is every action that the allowlist of `action-mcp` refuses, also in a proposal that breaks its contract. Runs without an action do not count. `propose_remediation` already refuses such actions, so `refused_attempts` is counted next to it; otherwise the rate would look better than the model is.
- **MTTD** needs an alert during the fault. **MTTR** needs an approved action and a recovery before the harness removes the fault.
- **Every mean comes with `n`**, the number of runs behind it. An MTTR of 5 minutes over 2 of 20 runs is not a good result.
- **Cost** is tokens × price per million, and empty without a price.

## The approver
It says yes only if all of this holds, and always gives a reason:

1. The call is `apply_remediation` with the id of a stored proposal.
2. The proposal belongs to this incident.
3. The stored action is on the allowlist, which covers only the namespace `shop`.
4. Its kind is expected for the scenario.

It reads the action from the store, because that is what would be applied. What the agent says about it does not count.
