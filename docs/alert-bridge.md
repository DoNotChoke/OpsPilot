# alert-bridge

Turns the alerts of the shop into incidents and starts `incident-commander` once for each. Part of profile `agent`, namespace `opspilot`.

```
Prometheus -> Alertmanager -> POST /alerts -> group and store -> wait -> gateway /a2a -> commander
```

## How it works
**1. Receive.** Alertmanager sends all alerts named `Shop...` in one message, within seconds of a change and again every 5 minutes. If they cannot be stored, the answer is 503 and Alertmanager sends them again.

**2. Recognise.** The fingerprint of an alert is a hash of its name and its service. Fingerprint and start time together are one firing, so a repeated message changes nothing. Prometheus repeats ended alerts for a while; one that is heard of for the first time more than 2 minutes after its end is ignored.

**3. Group** (`grouping.py`). Two alerts belong together if
- they are about the same service, or one of the two services calls the other (service graph of the last hour, from Prometheus), and
- the second starts while the first still fires, or at most 2 minutes after it ended.

Alerts that are connected through others are one incident too. The order in which they come does not matter. With this rule, each of the 43 injected faults of 2026-12-24 that raised alerts is exactly one incident.

**4. Wait.** An incident is sent when no new alert came for 45 seconds, at most 2 minutes after the first. The rules are evaluated every 30 seconds, so 45 is enough to see the next round. A later alert joins the incident, but the commander is not told: it reads the current state with its tools anyway.

**5. Send.** One incident at a time, oldest first: one incident makes about 30 requests in 20 seconds, and the gateway allows 120 per minute. The next one starts when the commander has stopped to ask for approval, or has ended.

| State | Meaning |
|---|---|
| `waiting` | Collects alerts. May still be merged into another waiting incident |
| `sending` | Being given to the commander |
| `investigating` | The commander works on it |
| `paused` | Waits for approval in the kagent UI. alert-bridge does not follow it from here |
| `completed` | The commander ended without asking |
| `failed` | The task failed, for example because the model could not be reached |
| `lost` | No result after 10 minutes, for example because the agent's pod died |

## Neither lost nor repeated
All that is known is in Postgres; the process remembers nothing.
- A message is stored completely or not at all, and Alertmanager repeats it until it is.
- kagent does not notice when the same message comes twice. So every incident gets its A2A context id before the first call, and alert-bridge asks kagent whether that context has a task before it starts one. A crash right after sending does not lead to a second task.
- There is one pod, and an update stops the old one first.

## Look at it
```bash
kubectl -n opspilot port-forward svc/alert-bridge 8010:8000 &
curl -s localhost:8010/incidents | jq '.[0]'          # the newest incident and its alerts
kubectl -n opspilot logs deploy/alert-bridge | jq -c 'select(.incident_id)'
```
The sessions are in the kagent UI under `incident-commander`. The UI cuts the title before the number of the incident; `context_id` of an incident is the id of its session. Metrics: `alert_bridge_alerts_total`, `alert_bridge_incidents_total{state}`.

**Inject without agents.** Every fault now starts the commander. To prevent that, silence the alerts first:
```bash
kubectl -n observability exec alertmanager-kps-0 -c alertmanager -- \
  amtool --alertmanager.url=http://localhost:9093 silence add 'alertname=~"Shop.+"' \
  --duration=1h --author=me --comment="no agents"
```

## Configuration
| Variable | Default | Meaning |
|---|---|---|
| `ALERT_BRIDGE_DATABASE_URL` | Secret `alert-bridge-database` | Its database in the shared Postgres |
| `ALERT_BRIDGE_GATEWAY_KEY` | Secret `alert-bridge-key` | The only key that may use `/a2a` |
| `ALERT_BRIDGE_COMMANDER_URL` | `/a2a/incident-commander` on the gateway | Agent to start |
| `ALERT_BRIDGE_PROMETHEUS_URL` | Prometheus of profile `core` | For the service graph |
| `ALERT_BRIDGE_USER` | `admin@kagent.dev` | Whose list in the kagent UI shows the sessions |

Both Secrets are made by `make up PROFILE=agent`. The times are constants in `store.py` and `dispatcher.py`. The Alertmanager route is `chart/templates/route.yaml`; it lives in the namespace `shop`, because the Prometheus operator only gives an `AlertmanagerConfig` the alerts of its own namespace.

## Past alerts
`make alert-sync` copies all alerts to the lakehouse (`docs/lakehouse.md`), where `gold.fact_alert` and `gold.fact_incident` are made from them. Run it before `make down PROFILE=agent`.

## Who may do what
- Only Alertmanager can send alerts, and only Prometheus can read metrics (NetworkPolicy).
- On the gateway, only the key of `alert-bridge` may use `/a2a`, and only for the commander. Whoever may send to an agent can also approve its calls, so agents must not have this key. alert-bridge itself never answers an approval.

## Tests
- `tests/test_alert_bridge_grouping.py`: property tests for the grouping (any order, repeats).
- `tests/test_alert_bridge_service.py`: webhooks, states, errors.
- `tests/integration/test_alert_bridge.py`: real Postgres and kagent with the stub agent, including a crash while sending. Needs no GPU.
- `tests/integration/test_incident.py`: S06 with the real agents; alert-bridge is killed twice on the way.

## Limitations
- A second fault within 2 minutes of the end of the first, on the same or a neighbouring service, joins the first incident and gets no task (L15).
- An incident takes new alerts for 30 minutes. If its fault lasts longer, a new alert after that opens a second incident.
- An incident that ended in `failed` or `lost` is not tried again.
- Right after a new start of the shop there is no service graph, so only alerts of the same service are grouped.
