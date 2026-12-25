# Demo: one incident from the fault to the postmortem

3 to 5 minutes on video. A payment failure is switched on, the agents find it, a person approves the fix, and the shop recovers. The scenario is S06, because it shows the whole way including the approval.

## Prepare (not on the video)
From an empty machine, with the tools of `docs/local-setup.md` and a model endpoint in `.env` (`docs/llm.md`):
```bash
make cluster-up
make up PROFILE=agent                 # includes core; the first time it downloads several GB
make status                           # everything running, within the budget
make llm-smoke CALLS=2                # the model answers and calls tools
```
Then let the shop run for an hour. The alerts and `get_service_health` compare with the usual values of the last hour.

In three terminals:
```bash
make port-forward                                              # Grafana :3000, password: make grafana-password
kubectl -n kagent port-forward svc/kagent-ui 8080              # kagent UI :8080
kubectl -n opspilot port-forward svc/alert-bridge 8010:8000    # incidents
```
Open these tabs: Grafana dashboard **Shop impact**, the agent `incident-commander` in the kagent UI, and Grafana → Explore → Tempo.

Check that it is quiet. This must print nothing:
```bash
curl -s localhost:9090/api/v1/alerts | jq -r '.data.alerts[].labels | select(.alertname | startswith("Shop")) | .alertname'
```

## The script
| Time | Do | Say |
|---|---|---|
| 0:00 | Show **Shop impact**: orders come in, no errors | A shop of 17 services with simulated customers. The agents may read its metrics, logs, traces and changes |
| 0:20 | `make chaos SCENARIO=S06 DURATION=15m` | Half of the payments now fail. The cause is written to a file that no agent can read, so the answer can be checked |
| 0:40 | Orders on the dashboard drop. Cut until the incident appears, 2 to 3 minutes: `curl -s localhost:8010/incidents \| jq '.[0] \| {id, state, alerts: [.alerts[].summary]}'` | Nobody started an agent. Several alerts became one incident |
| 1:10 | Reload the kagent UI, open the new session | The commander asks triage, then root cause, then remediation |
| 1:40 | Open the answer of `rca-agent` | It names service, kind of fault and evidence. Compare with the truth: `jq .record data/truth/active.json` |
| 2:10 | Copy the `proposal_id` from "Approval required", then `kubectl -n opspilot logs deploy/action-mcp \| grep <proposal_id>` | The UI shows only the id (L14), so look up the change: one flag from `50%` to `off`. Nothing has changed yet |
| 2:40 | Press **Approve** | Only now is it applied, exactly what was dry-run |
| 2:50 | Cut 2 to 3 minutes. Dashboard: errors go to zero | `verify_slo` waits until the shop is healthy again |
| 3:20 | Last answer of the commander, then the postmortem (below) | Every step is in the timeline |
| 3:50 | `docs/results-mvp.md` | One good run proves little. This is the result over all scenarios, with the failures |

The postmortem, with the id of the incident:
```bash
kubectl -n opspilot exec deploy/action-mcp -- cat /data/postmortems/<incident>.md
```

## Afterwards
The fault ends by itself after 15 minutes, or at once with `make chaos-stop`. Wait 15 minutes before a second take, otherwise `rca-agent` still sees the changes of the first one.

## If something goes wrong
| What | Do |
|---|---|
| No incident after 5 minutes | Is an alert firing at http://localhost:9090/alerts? Are the alerts silenced (`docs/alert-bridge.md`)? |
| State `failed` | The model was away. Check the tunnel and `make llm-smoke`, then start again. The incident is not tried twice |
| The commander ends without a postmortem | Known with this small model (L13). The timeline is complete anyway |
| The proposal is something else than the flag | Press **Reject** and take it again. This happens, see the results |
