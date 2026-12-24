# Evidence P1-07 Five agents + HITL

T28, `triage-agent` and `rca-agent`. T29 adds the other three.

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
