# Evidence P1-05 action-mcp

The first sections are about `propose_remediation` (T22), the last ones about the other four tools (T23).

## Real dry runs (2026-12-24)
Answers of the server on kind; `reason`, `proposal_id` and `expires_at` are left out:

| Action | Risk | `dry_run_diff` |
|---|---|---|
| `rollback` of `currency` | medium | `-spec.template.spec.containers[currency].image: "ghcr.io/open-telemetry/demo:3.2.0-currency"`<br>`+spec.template.spec.containers[currency].image: "ghcr.io/open-telemetry/demo:3.2.0-currency-hotfix1"` |
| `scale` of `recommendation` to 3 | low | `-spec.replicas: 1`<br>`+spec.replicas: 3` |
| `restart` of `payment` | low | `+spec.template.metadata.annotations.kubectl.kubernetes.io/restartedAt: "2026-12-23T17:55:44Z"` |

`currency` was healthy, so the version before it is the broken one of S05. `toggle_flag` is tried in the integration test, with a flag that is on.

## Refusals
| Asked | `reason` |
|---|---|
| `delete` of `currency` | Not on the allowlist. Input tag 'delete' found using 'kind' does not match any of the expected tags: 'rollback', 'scale', 'restart', 'toggle_flag' |
| `restart` of `astronomy-db` | Not on the allowlist. target.name: Input should be 'ad', 'cart', ... or 'shipping' |
| `paymentFailure` to `off`, while off | Nothing would change: it is already so. |

## Stored for 15 minutes
```
          id           |   kind   |  risk  |   ttl
-----------------------+----------+--------+----------
 prop-534c7e7719a1454c | rollback | medium | 00:15:00
 prop-3f210aa3fb2f27a1 | scale    | low    | 00:15:00
 prop-edaca46c0a2e70f2 | restart  | low    | 00:15:00
```

## Audit line
```json
{"ts": "2026-12-23T17:55:44.479+00:00", "level": "INFO", "logger": "audit", "message": "audit", "tool": "propose_remediation", "outcome": "refused", "incident_id": "evidence-t22", "action": {"kind": "delete", "target": {"namespace": "shop", "kind": "Deployment", "name": "currency"}, "params": {}}, "reason": "Not on the allowlist. ...", "trace_id": "f85ae7ad4820f8a4fef3a03081bb6d4d"}
```

## Tests
- **No way around the allowlist:** `test_no_input_leads_outside_the_allowlist` generates 1500 inputs per run: random JSON, near misses such as `currency/exec` or `shop/../kube-system`, and valid actions. Twelve limits were broken on purpose, one at a time. The tests caught eleven; the twelfth was a redundant condition and is removed.
- **Nothing changes:** `test_every_kind_is_dry_run_and_nothing_changes` compares all Deployments, ReplicaSets and ConfigMaps in `shop` before and after the four dry runs.
- **Permissions:** `test_the_account_can_patch_only_what_is_on_the_allowlist` asks `kubectl auth can-i --as=system:serviceaccount:opspilot:action-mcp`: no `get` in `kube-system`, no `delete` or `create` in `shop`, no Secrets, no exec, no patch of `astronomy-db`.

Latency of 60 proposals: p50 12 ms, p95 15 ms. Profile `agent`: 5.90 of 11 GiB requested.

## Two faults repaired through the gateway (T23, 2026-12-24)
`tests/integration/test_action.py` injects the fault and then acts as `remediation-agent` will after an approval, with its key.

| Fault | `verify_slo` during the fault | Action | `verify_slo` afterwards |
|---|---|---|---|
| S05 bad deploy | `rollout is not finished: 1 of 1 pods updated, 1 available`, `unready_pods is 1, limit 0` | `rollback` of `currency` | recovered after 60 s: 0 % errors, p99 18 ms |
| S06 payment errors | `error_ratio is 0.105, limit 0.05` | `toggle_flag` `paymentFailure` to `off` | recovered after 180 s: 0 % errors, p99 8 ms |

Audit lines of S05, shortened. The second call uses the same proposal again:
```json
{"ts": "2026-12-24T02:23:13.826+00:00", "logger": "audit", "proposal_id": "prop-5938dcf3dd36e6e8", "incident_id": "test-action", "outcome": "applied", "tool": "apply_remediation", "audit_id": "aud-a1c2385090cceca7", "detail": "rollback currency, risk medium, prop-5938dcf3dd36e6e8\n-spec...image: \"...:3.2.0-currency-hotfix1\"\n+spec...image: \"...:3.2.0-currency\"", "trace_id": "bfbc81ea6b2058a5f3800d73e8f0dd2e"}
{"ts": "2026-12-24T02:23:13.868+00:00", "logger": "audit", "proposal_id": "prop-5938dcf3dd36e6e8", "outcome": "refused", "tool": "apply_remediation", "audit_id": "aud-c731b8e7a014c824", "detail": "prop-5938dcf3dd36e6e8: This proposal was already used at 2026-12-24T02:23:13Z. Propose again if needed.", "trace_id": "48bd11383bac097813027ae5a493c519"}
```

## Who may apply
- `kagent`, `alert-bridge`, `evals` and `test` can propose. Their tool list lacks `apply_remediation`, and a call gets `unknown resource`; the gateway logs `authorization denied for tool: apply_remediation`.
- From a pod in namespace `kagent`, `opsdata-mcp` answers, but a request to `action-mcp` times out.

## Why verify_slo looks at two minutes
Raw samples of the failed calls to `payment` during S06. Its first errors were logged at 09:19:36:
```
09:18:59=0  09:19:51=3  09:20:06=3  09:20:21=7
```
In a window of one minute, the step from 0 to 3 is visible only from 09:19:51 to 09:19:59. An earlier version looked every 10 seconds, missed it, and called `payment` recovered while the fault was active.
