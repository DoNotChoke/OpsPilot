# action-mcp

MCP tools that change the shop, each after approval by a person. Part of profile `agent`, namespace `opspilot`. So far it can only propose; applying comes with T23, together with the gateway route.

| Tool | Does |
|---|---|
| `propose_remediation(incident_id, action)` | Checks an action, tries it without changing anything, and stores it for 15 minutes |

## propose_remediation
1. **Allowlist** (`allowlist.py`, ADR 0005): the action must fit one of four strict types.
2. **Dry run** (`changes.py`): the action becomes one JSON patch, sent to Kubernetes with `dryRun=All`. Kubernetes validates it and returns the result without storing it.
3. **Diff:** current object against that result, one line per value.
4. **Proposal** (`proposals.py`): the patch is stored in Postgres under an id that cannot be guessed.

| Kind | Params | Limits | Risk |
|---|---|---|---|
| `rollback` | `revision` (optional) | An older revision; default: the newest one that is another version, not just a restart | medium |
| `scale` | `replicas` | 1 to 5 | low up, medium down |
| `restart` | | | low |
| `toggle_flag` | `flag`, `value` | Existing flags, only to `off` | low |

Targets are 13 Deployments in `shop`, or `flagd-config` for flags. `astronomy-db`, `valkey-cart`, `flagd` and `load-generator` are left out (ADR 0005).

The answer is described in `contracts/proposal_result.schema.json`:
- `allowed: false` with a `reason`: not on the allowlist, the target or flag does not exist, nothing would change, or Kubernetes refuses it. The model can correct itself.
- An error: Kubernetes or Postgres did not answer. There is no proposal then.
- Values of environment variables are `(hidden)` in the diff, because they can be passwords.

The patch begins with a test of the object's version. If someone changes the object after the proposal, the patch fails.

## Audit log
Every call that reaches the tool writes one JSON line with `"logger": "audit"`: `outcome` (`proposed`, `refused` or `error`), `incident_id`, the action as asked, `proposal_id` or `reason`, and `trace_id`. A call with a malformed `incident_id` or without an action is refused earlier and leaves only the normal line.
```bash
kubectl -n opspilot logs deploy/action-mcp | grep '"audit"'
```

## Run and configure
```bash
make build SVC=action-mcp        # after a code change: build, load, restart
```

| Variable | Default |
|---|---|
| `ACTION_DATABASE_URL` | Required. From the Secret `action-mcp-database`, created by `make up` |
| `ACTION_KUBERNETES_URL` | `https://kubernetes.default.svc` |
| `ACTION_PORT`, `ACTION_LOG_LEVEL` | `8000`, `INFO` |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | Not set: no traces. The chart sets the collector |

The limits of ADR 0005 and the 15 minutes are code, not settings. To add a Deployment, change `allowlist.py` and `deployments` in `chart/values.yaml`; a test compares them.

## Limitations
- The server does not check who calls. Anything in the cluster can propose, which changes nothing but adds rows. T23 closes this before anything can be applied.
- A rollback goes to the version before, also if that one was broken. The person must read the image in the diff.
- `patch` cannot be limited to some fields in Kubernetes. That only the replicas, the pod template or the flag file change is up to the code and its property tests.
- Old proposals stay in the table; they are the history of an incident.
