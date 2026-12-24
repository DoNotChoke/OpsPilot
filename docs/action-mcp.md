# action-mcp

MCP tools that change the shop, each after approval by a person. Part of profile `agent`, namespace `opspilot`. Agents reach it at `http://gateway.agentgateway:8080/mcp/action`, with their gateway key.

| Tool | Does |
|---|---|
| `propose_remediation(incident_id, action)` | Checks an action, tries it without changing anything, and stores it for 15 minutes |
| `apply_remediation(proposal_id)` | Makes exactly the change of a proposal, once. Only for the client `remediation-agent` |
| `verify_slo(incident_id, service, wait="5m")` | Waits until the service has recovered, and says whether it did |
| `get_incident_timeline(incident_id)` | What was proposed, applied and verified |
| `write_postmortem(incident_id, markdown)` | Stores the postmortem |

The answers are described in `contracts/`: `proposal_result`, `apply_result`, `slo_result`, `incident_timeline` and `postmortem_result`.

## propose_remediation
1. **Allowlist** (`allowlist.py`, ADR 0005): the action must fit one of four strict types.
2. **Dry run** (`changes.py`): the action becomes one JSON patch, sent to Kubernetes with `dryRun=All`. Kubernetes validates it and returns the result without storing it.
3. **Diff:** current object against that result, one line per value.
4. **Proposal** (`store.py`): the patch is stored in Postgres under an id that cannot be guessed.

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

## apply_remediation
- The proposal is marked as used first, then its patch is sent. An unknown, expired or used proposal is `refused`, and so is one whose target has changed since.
- `applied` means that Kubernetes accepted the change, not that the service has recovered.
- After an error such as a timeout, nobody knows whether the change was made. The proposal stays used; look at the state before proposing again.

Two rules decide who may call it (ADR 0006): the policy `action-tools` in `gateway/config/policies.yaml`, and a NetworkPolicy that lets only the gateway and Prometheus reach the pod. Other clients do not see the tool. The approval itself is asked by kagent (`requireApproval`, P1-07).

## verify_slo
It looks every 10 seconds and answers as soon as all of this holds, at the earliest after a minute:

- All pods have run the current version for a minute. S05 is visible only here, because the old pod keeps serving.
- Requests of the last 2 minutes: at most 5 % errors, p99 at most 500 ms, and at least 30 % of the usual traffic (median of 3 hours).
- Pods in the last minute: no restarts, none unready, at most 90 % of the CPU limit and 95 % of the memory limit.

Otherwise `recovered` is false after `wait` (1 to 10 minutes), and `problems` names each value and its limit. After a bad deploy it takes about 1 minute, after a flag about 3. The gateway waits 11 minutes for this server instead of the usual 10 seconds; a client needs a timeout above `wait` too.

## Timeline and postmortem
The timeline holds the calls to this server, not alerts or the diagnosis. Its times are those of the database. The postmortem is one file per incident in `/data/postmortems` on a volume; writing again replaces it. Phase 2 moves them to object storage.
```bash
kubectl -n opspilot exec deploy/action-mcp -- ls /data/postmortems
```

## Audit log
Every call that reaches the tool writes one JSON line with `"logger": "audit"`: `tool`, `outcome`, `incident_id`, `audit_id`, `detail` and `trace_id`, and what was asked. For an applied change, `detail` holds the diff. A call with malformed arguments, such as a bad `incident_id`, is refused earlier and leaves only the normal line. A call that the gateway refuses appears in the log of the gateway.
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
| `ACTION_PROMETHEUS_URL` | `http://kps-prometheus.observability:9090` |
| `ACTION_POSTMORTEM_DIR` | `/data/postmortems` |
| `ACTION_PORT`, `ACTION_LOG_LEVEL` | `8000`, `INFO` |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | Not set: no traces. The chart sets the collector |

The limits of ADR 0005 and 0006 and the 15 minutes are code, not settings. To add a Deployment, change `allowlist.py` and `deployments` in `chart/values.yaml`; a test compares them.

## Limitations
- The server itself does not check who calls; the gateway and the NetworkPolicy do. `kubectl port-forward` goes around both, but needs admin access.
- Every client can propose and write postmortems for any incident. Neither changes the shop.
- The limits of `verify_slo` fit the light traffic of the demo. A fault that ends by itself also counts as recovered.
- `make down PROFILE=agent` removes the volume with the postmortems. The database keeps its volume.
- A rollback goes to the version before, also if that one was broken. The person must read the image in the diff.
- `patch` cannot be limited to some fields in Kubernetes. That only the replicas, the pod template or the flag file change is up to the code and its property tests.
- Old proposals stay in the table; they are the history of an incident.
