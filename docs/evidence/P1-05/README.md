# Evidence P1-05 action-mcp

So far T22: `propose_remediation`.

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
