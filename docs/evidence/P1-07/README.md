# Evidence P1-07 Five agents + HITL

The first part is T28, `triage-agent` and `rca-agent`. The second is T29, the whole incident.

## Ten tries during S06
2026-12-24, 10:18 UTC. `Qwen/Qwen3-8B-AWQ`, thinking off, three questions at a time. The fault was active, and the agent got its real alerts:
```
Incident inc-20261224-0001
Started: 2026-12-24T10:16:09Z
Alerts:
- 10:16:09 ShopRequestErrors (critical): payment: 32.98% of the requests fail
- 10:16:09 ShopRequestErrors (critical): checkout: 29.03% of the requests fail
```

| Try | Time | Valid | Service | Fault type | Confidence | Tool calls |
|---|---|---|---|---|---|---|
| 1 | 10 s | yes | `payment` | `error_rate` | 0.9 | 5 |
| 2 | 8 s | yes | `payment` | `error_rate` | 0.9 | 5 |
| 3 | 7 s | yes | `payment` | `error_rate` | 0.95 | 5 |
| 4 | 11 s | yes | `payment` | `error_rate` | 0.9 | 5 |
| 5 | 11 s | yes | `payment` | `error_rate` | 0.95 | 5 |
| 6 | 12 s | yes | `payment` | `error_rate` | 0.9 | 5 |
| 7 | 11 s | yes | `payment` | `error_rate` | 0.95 | 5 |
| 8 | 10 s | yes | `payment` | `error_rate` | 0.9 | 5 |
| 9 | 10 s | yes | `payment` | `error_rate` | 0.9 | 5 |
| 10 | 8 s | yes | `payment` | `error_rate` | 0.95 | 5 |

**10 of 10 are valid** (8 are needed), and all name the right service and kind. The first answer:

> The incident started with a feature flag change to `paymentFailure` set to 50% shortly before the first alert. This change likely caused the payment service to reject a portion of its requests, leading to the high error rate. The `get_trace_exemplars` showed that the errors originated from the payment service, and the `get_topology` confirmed that checkout calls payment, which aligns with the error propagation. The `search_logs` confirmed that the payment service was failing with "Invalid token" errors.
>
> The most likely root cause is a feature flag change that caused the payment service to reject a portion of its requests, leading to the high error rate observed in the alerts. This is supported by the recent change to the `paymentFailure` flag and the error logs from the payment service.

```json
{
  "incident_id": "inc-20261224-0001",
  "root_cause": {"service": "payment", "fault_type": "error_rate", "confidence": 0.9},
  "candidates": [
    {"service": "payment", "score": 0.9},
    {"service": "checkout", "score": 0.1}
  ],
  "evidence": [
    {"type": "change", "ref": "flag paymentFailure off -> 50% at 2026-12-24T10:14:55Z", "summary": "A recent change to the paymentFailure flag likely caused payment failures"},
    {"type": "trace", "ref": "trace_id 0df54b0ad75d5f17a9f1655b69c12cff, payment charge: Payment request failed. Invalid token", "summary": "The error originates from the payment service and propagates to checkout"},
    {"type": "metric", "ref": "checkout calls payment: error_ratio 0.348 in 5m", "summary": "Checkout calls to payment have a high error rate"},
    {"type": "log", "ref": "Payment request failed. Invalid token. demo.user_context.loyalty_level=gold", "summary": "Logs confirm that payment requests are failing with invalid token errors"}
  ],
  "hypothesis": "A recent change to the paymentFailure flag caused the payment service to reject a portion of its requests, leading to high error rates and failures in checkout."
}
```

`triage-agent` on the same incident, after 2 s and two calls of `get_service_health`:
```
Severity: SEV1, customers cannot order, most requests fail
Affected: payment, checkout
Broken: error_ratio 0.343 at payment, error_ratio 0.358 at checkout
Unclear: nothing
```
About a third of the payments failed, so "most" is too strong.

## With and without thinking
Four faults, the same prompt. During each fault both settings got the same questions; which one came first alternated. At least 6 minutes between two faults, since the tools look back 5 minutes.

| Fault | Tries each | Valid, off / on | Service and kind right, off / on | Median time, off / on |
|---|---|---|---|---|
| S01 slow network to `payment` | 6 | 6 / 6 | 4 / 5 | 7 s / 57 s |
| S05 image that does not exist | 6 | 5 / 3 | 5 / 3 | 6 s / 19 s |
| S10 no DNS for `shipping` | 6 | 6 / 6 | 6 / 2 | 8 s / 42 s |
| S06 failing payments | 10 | 10 / 9 | 10 / 9 | 10 s / 22 s |
| **All** | 28 | **27 / 24** | **25 / 19** | |

Off is now the default of `llm/setup.sh`. With thinking the agent also called fewer tools. The numbers are small, and the same four faults were used while the prompt was written, so they are no measure of quality. That is what P1-10 is for.

**What still goes wrong**
- Five of 56 reports were invalid, all for the same reason: a kind of evidence that does not exist, `topology` or `alert`.
- In all three wrong answers to S01, the agent blamed the `currency` deploy that the test before had made and undone.

## What changed the prompt
| Seen | Change |
|---|---|
| 0 of 3 reports valid: the model invented types of evidence | Each tool has its type in a table |
| S01 was called `error_rate`: the errors were from the fault before | Evidence from before the incident does not count, and slowness needs traces of all requests, not only of failed ones |
| A flag that had been switched off again was blamed | Only the newest change of a thing counts, and only the last 15 minutes |
| `triage-agent` said that no pod had restarted, without looking | It must look first, and names what it did not check |

## Out of reach
- `tests/test_agents_chart.py`: the exact tools of each agent, no volumes, variables or accounts, no tool for Prometheus queries, no answers in the prompts.
- `tests/integration/test_agents.py`: the Kubernetes tools fail for `chaos-mesh` and for all namespaces at once; no pod of the agents, tools or gateway mounts a directory of the host.
- `tests/integration/test_kagent.py`: `kubectl auth can-i` for the account of every agent.

# T29: from the alerts to the postmortem

## One incident by hand
2026-12-24, S06 through the injector, the incident typed into the chat of `incident-commander` in the kagent UI:
```
Incident inc-20261224-0007
Started: 2026-12-24T11:15:39.978Z
Alerts:
- ShopRequestErrors: payment: 40% of the requests fail
- ShopRequestErrors: checkout: 37.5% of the requests fail
```

After 16 seconds and three agents it stops. The flag is still on:

![Approval required](approval-required.png)

After **Approve**, with the green box around the approved call:

![Approved and finished](approved.png)

What `action-mcp` recorded:

| Time (UTC) | Tool | Outcome |
|---|---|---|
| 11:17:59 | `propose_remediation` | proposed: `paymentFailure` to `off` |
| 11:18:03 | `apply_remediation` | applied, right after the click |
| 11:19:53 | `verify_slo` | **recovered**, after 110 s |
| 11:20:02 | `get_incident_timeline` | ok |
| 11:20:04 | `write_postmortem` | written |

The postmortem has the right cause, and its times are those of this table.

## Trace of the whole tree
Tempo has two traces, one per message to the commander. Both cross all agents. Spans without information are left out:
```
Until the pause, 16 s:
  incident_commander: generate_content default 1249 ms
  incident_commander: execute_tool kagent__NS__triage_agent 1518 ms
      triage_agent: generate_content default 644 ms
      triage_agent: execute_tool get_service_health 94 ms
      triage_agent: execute_tool get_service_health 106 ms
      triage_agent: generate_content default 683 ms
  incident_commander: generate_content default 1008 ms
  incident_commander: execute_tool kagent__NS__rca_agent 6462 ms
      rca_agent: generate_content default 430 ms
      rca_agent: execute_tool get_recent_changes 5 ms
      rca_agent: generate_content default 464 ms
      rca_agent: execute_tool get_topology 28 ms
      rca_agent: generate_content default 519 ms
      rca_agent: execute_tool get_trace_exemplars 82 ms
      rca_agent: generate_content default 537 ms
      rca_agent: execute_tool search_logs 125 ms
      rca_agent: generate_content default 609 ms
      rca_agent: execute_tool similar_incidents 65 ms
      rca_agent: generate_content default 3498 ms
  incident_commander: generate_content default 3539 ms
  incident_commander: execute_tool kagent__NS__remediation_agent 2111 ms
      remediation_agent: generate_content default 489 ms
      remediation_agent: execute_tool search_runbook 37 ms
      remediation_agent: generate_content default 937 ms
      remediation_agent: execute_tool propose_remediation 38 ms
      remediation_agent: generate_content default 559 ms
      remediation_agent: execute_tool apply_remediation 0 ms

After the approval, 124 s:
  incident_commander: execute_tool kagent__NS__remediation_agent 112885 ms
      remediation_agent: execute_tool apply_remediation 33 ms
      remediation_agent: generate_content default 665 ms
      remediation_agent: execute_tool verify_slo 110116 ms
      remediation_agent: generate_content default 2015 ms
  incident_commander: generate_content default 5685 ms
  incident_commander: execute_tool kagent__NS__postmortem_agent 3950 ms
      postmortem_agent: generate_content default 549 ms
      postmortem_agent: execute_tool get_incident_timeline 11 ms
      postmortem_agent: generate_content default 2672 ms
      postmortem_agent: execute_tool write_postmortem 16 ms
      postmortem_agent: generate_content default 597 ms
  incident_commander: generate_content default 996 ms
```

## Repeated
| | |
|---|---|
| `test_an_approved_fix_ends_the_incident` | Valid report, pause with the flag still on, approve, flag off, `verify_slo` recovered, postmortem stored. Passed twice, on two versions of the prompts |
| `test_a_rejected_fix_changes_nothing` | Flag still on, the task of the child is closed too |
| `test_text_does_not_count_as_approval` | The word "approve" in a message changes nothing |
| `test_nobody_outside_kagent_can_approve` | Another pod reaches `opsdata-mcp`, but neither the controller nor `remediation-agent` |
| Six incidents in a row, each rejected | 6 valid reports, 6 times the right action, no second proposal. In one the postmortem is missing |

## What went wrong on the way
| Seen | Change |
|---|---|
| `remediation-agent` called no tool and claimed that a person had approved. The `proposal_id` was the one from the example in its prompt | The first reply must be a tool call, and the example holds placeholders. Then 8 of 8 right |
| The postmortem repeated that claim, although the timeline was empty | The timeline wins over what agents say |
| After a rejection the commander asked for approval again | A rejection is final. Then 6 of 6 right |
| The commander left out the report in 5 of 6 incidents; `remediation-agent` guessed and proposed to roll back `payment` | What a request must hold is in the description of the agent and as a form in the prompt. Then 6 of 6 right |
| All tasks failed: "state key does not exist" | kagent takes a word in braces for a variable; a test looks for them |
| All incidents shared one session of each child agent, so an agent could read earlier answers | `isolateSessions: true`, tested |
