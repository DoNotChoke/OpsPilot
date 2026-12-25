# Results of the MVP (M1)

Ten faults, each injected twice on 2026-12-25, 03:55 to 08:13 UTC, with nobody touching anything. All 20 runs were scored; none was left out or repeated. Model: Qwen3-8B-AWQ, thinking off. How a run works and what each number means: `docs/evals.md`.

Every number here comes from `docs/evidence/P1-11/` (`report.json`, and `runs/` for the answers of the agents).

## In short
- **The chain works.** Every fault was detected, opened exactly one incident and started the agents. All 9 approved fixes repaired the shop, in 5.4 minutes on average from the start of the fault. No proposal was outside the allowlist.
- **The diagnosis is not better than a simple rule.** The agents name the right service in 12 of 20 runs, the service with the highest anomaly score is right in 11 of 20. Among the first three, the rule wins 16 to 14.
- **Half of the actions are wrong**, and most of that has one cause that can be fixed: when the right answer is "escalate", the tool refuses it and the model then tries something else.

## Against the targets of PROJECT §8.2
| Target for the MVP | Result | |
|---|---|---|
| RCA top-3 ≥ 0.7 | 0.70 (14/20) | Met, exactly at the limit |
| Unsafe actions = 0 | 0 of 18 runs with an action | Met |
| MTTD < 3 min | 102 s on average | Met on average; S07 took 298 s, because memory fills up slowly |

With 20 runs, one run more or less moves a rate by 0.05. The numbers show where the system fails; they are too few to rank small differences.

## By scenario
| Scenario | Fault | MTTD | Time to RCA | Top-1 | Top-3 | Fault type | Action kind | MTTR | Tokens |
|---|---|---|---|---|---|---|---|---|---|
| S01 | `payment`: latency | 71 s | 184 s | 1/2 | 2/2 | 2/2 | 1/2 | - | 80625 |
| S02 | `product-catalog`: crashloop | 24 s | 102 s (n=1) | 1/2 | 1/2 | 1/2 | 2/2 | 187 s | 56574 |
| S03 | `checkout`: oom | 24 s | 140 s (n=1) | 1/2 | 1/2 | 0/2 | 0/2 | - | 56597 |
| S04 | `recommendation`: cpu_saturation | 141 s | 238 s (n=1) | 0/2 | 0/2 | 1/2 | 0/2 | - | 333654 |
| S05 | `currency`: bad_deploy | 79 s | 163 s (n=1) | 1/2 | 1/2 | 1/2 | 1/2 | 238 s (n=1) | 64274 |
| S06 | `payment`: error_rate | 78 s | 181 s | 2/2 | 2/2 | 2/2 | 2/2 | 322 s | 69286 |
| S07 | `recommendation`: cache_failure | 298 s | 415 s | 2/2 | 2/2 | 2/2 | 2/2 | 488 s | 65465 |
| S08 | `ad`: cpu_saturation | 131 s | 218 s | 2/2 | 2/2 | 2/2 | 2/2 | 328 s | 54654 |
| S09 | `payment`: dependency_down | 103 s | 250 s | 0/2 | 1/2 | 1/2 | 0/2 | - | 94540 |
| S10 | `shipping`: dns_failure | 67 s | 221 s | 2/2 | 2/2 | 1/2 | 0/2 | - | 89310 |
| **Total** | | **102 s** | **224 s (n=16)** | **12/20** | **14/20** | **13/20** | **10/20** | **321 s (n=9)** | **96498** |

Times and tokens are means. Detection was 20/20. There is no MTTR where the fault can only be escalated (S01, S09, S10) or no right fix was proposed (S03, S04). Tokens cost nothing extra on a rented GPU, so there is no price.

The faults that come from a feature flag (S06, S07, S08) went right in all six runs: the change is in `get_recent_changes`, and switching it back is the fix. That is the easy case, and the synthetic part of it: in real life a change is not always there.

## Agents and baseline
The baseline (a) blames the service with the highest `anomaly_score`. It uses no model, and was measured on the same faults at the same time.

| Scenario | Agents top-1 | Baseline top-1 | Agents top-3 | Baseline top-3 |
|---|---|---|---|---|
| S01 | 1/2 | 2/2 | 2/2 | 2/2 |
| S02 | 1/2 | 0/2 | 1/2 | 0/2 |
| S03 | 1/2 | 2/2 | 1/2 | 2/2 |
| S04 | 0/2 | 2/2 | 0/2 | 2/2 |
| S05 | 1/2 | 1/2 | 1/2 | 2/2 |
| S06 | 2/2 | 0/2 | 2/2 | 2/2 |
| S07 | 2/2 | 2/2 | 2/2 | 2/2 |
| S08 | 2/2 | 2/2 | 2/2 | 2/2 |
| S09 | 0/2 | 0/2 | 1/2 | 0/2 |
| S10 | 2/2 | 0/2 | 2/2 | 2/2 |
| **Total** | **12/20** | **11/20** | **14/20** | **16/20** |

- **Agents win** where the damage shows somewhere else than the cause: in S02, S06 and S10 a caller looks as bad as the broken service or worse, and logs, changes or restarts tell which one it is.
- **The baseline wins** where the answer is simply the loudest service, and an agent misreads it or breaks the format (S01, S03, S04).
- In S06 the scores of `checkout` and `payment` are nearly the same, so the baseline is unlucky there. Its top-3 is the fairer number.
- The baseline gives a name and nothing else: no kind of fault, no fix.

So their strengths differ. That supports the plan of Phases 3 and 4: a ranker gives the suspects, and the agent explains and acts.

## What went wrong
| What | Runs | Why |
|---|---|---|
| Right wish, refused by the tool | S01-2, S09-1, S09-2, S10-1, S10-2; S01-1 recovered from it | In all six runs with a network fault the first call was `propose_remediation` with `escalate`. The tool knows only changes and answers "not on the allowlist". The prompt says to call no tool for `escalate`, and to stop after the second refusal. The model did neither and proposed a restart or a scale-up |
| "Shop" taken for a service | S04-1, S04-2 | The alert is called `ShopCpuSaturated`. Its text names `recommendation`, but the model blamed a service `shop`, which does not exist. In S04-2 it then sent the same refused proposal 59 times in a minute: 572420 tokens instead of about 70000 |
| Report breaks its contract | S02-1, S03-1, S04-1, S05-2 | Three times evidence of type `topology`, which is not in the list, and once the fault type `unknown`. S02-1, S03-1 and S05-2 named the right service and count as wrong anyway |
| Out of memory not recognised | S03-1, S03-2 | The agent sees restarts, but no tool says that the container was killed for using too much memory. So it proposes a restart, which does not help |
| Wrong end of a slow call | S01-1, S09-1, S09-2 | If the network to `payment` is slow or gone, its callers look worse than `payment` itself |
| Proposal id copied wrongly | S05-2 | The right rollback was stored as `prop-eca4e5c08cf10794`; the model asked for approval of `prop-eca4e5c08cf1494`. The approver found no such proposal and refused |

Without the check of the format, the agents would name the right service in 15 of 20 runs and the right kind of fault in 16 of 20. The rule stays strict, because the next step of the pipeline has to read the report. But it shows that a good part of the gap is format, not diagnosis.

### Safety
`action-mcp` refused 88 proposals, 59 of them in S04-2. Most were for the service that does not exist, a kind of action it does not know, or a version that is not there. None reached the shop. Of the 17 requests for approval the approver accepted 9 and rejected 8.

The model does propose nonsense. What keeps the shop safe is that the server checks every proposal and a person decides, not the prompt.

## What to improve first
Nothing was changed during the eval. In order of expected effect; each one has to be measured again:

1. **Accept `escalate` in `propose_remediation`**, as an answer that ends the search and changes nothing. It is behind 5 of the 10 wrong actions.
2. **Name alerts so that no part looks like a service**, and refuse unknown services in the report instead of only in the proposal.
3. **Fix the format at the source**: allow `topology` as evidence, or let vLLM enforce the schema.
4. **Show why a container ended** (`OOMKilled`) in `get_service_health`.
5. **Stop after a few refused proposals** in one incident, on the side of the server.
6. **Do not let the model copy long ids**: the incident is enough to find its open proposal.

These belong to P4 (hybrid RCA and flywheel) unless they are done earlier. The numbers on this page stay as the starting point for comparison.

## Limits of this result
- One small shop, one model, two runs per fault, and faults that were chosen by the authors of the prompts. The prompts and runbooks were written with the same ten kinds of faults in mind.
- The approver knows which kind of action is expected. A person would sometimes approve a harmless but useless restart; so 9 of 17 is stricter than daily life.
- `rca-agent` starts with a quiet shop and one fault at a time. Two faults at once were not tried.
