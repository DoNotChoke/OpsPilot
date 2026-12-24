# Agents of OpsPilot

What the agents do and how to change them. How kagent runs agents and how to talk to them over A2A is in `agents/README.md`.

| Agent | Answers | Tools |
|---|---|---|
| `triage-agent` | Four lines: severity, affected services, broken service levels, what is unclear | `get_service_health`, `k8s_get_resources`, `k8s_get_events` |
| `rca-agent` | One or two sentences, then an `RCAReport` as a JSON block (`contracts/rca_report.schema.json`) | `get_topology`, `get_recent_changes`, `search_logs`, `get_trace_exemplars`, `similar_incidents` |
| `remediation-agent` | What was done, then a `RemediationProposal` as a JSON block (`contracts/remediation_proposal.schema.json`) | `search_runbook`, `propose_remediation`, `apply_remediation` (**waits for approval**), `verify_slo` |
| `postmortem-agent` | Where the postmortem is stored, and one lesson | `get_incident_timeline`, `write_postmortem` |
| `incident-commander` | Six lines for people | The four agents above, nothing else |

## How an incident runs
```
incident-commander
  1. triage-agent        how bad is it
  2. rca-agent           RCAReport
  3. remediation-agent   runbook -> propose (dry run) -> apply: PAUSED until a person decides
                         approve -> the change is made -> verify_slo, up to 5 minutes
                         reject  -> nothing changes, no second proposal
  4. postmortem-agent    timeline -> postmortem on the volume of action-mcp
```
The commander passes the report on inside its request, since an agent sees only what is written to it. It takes about 15 to 20 seconds to the approval. After a yes it takes two to four minutes, nearly all of it waiting for the metrics.

`alert-bridge` starts the commander by itself when alerts fire (`docs/alert-bridge.md`).

**Do not believe the text.** A small model can claim that something was approved or has recovered. What really happened is in the timeline of `action-mcp` and in the tool results of the task (`results` in `tests/integration/a2a.py`), and the evals must read it there.

## Approve or reject
In the kagent UI (`kubectl -n kagent port-forward svc/kagent-ui 8080`): open `incident-commander`, then the session that `alert-bridge` started, or send an incident yourself, and wait for "Approval required". Next to the buttons is only the `proposal_id`. Look up what it would change first (L14): `kubectl -n opspilot logs deploy/action-mcp | grep <proposal_id>`. Over A2A: `decide` in `tests/integration/a2a.py`, described in `agents/README.md`.

What keeps a change from happening without a person:
- `requireApproval` is written by the template, for every agent that has `apply_remediation`. No value can leave it out.
- Only `remediation-agent` uses the gateway key that may apply (Secret `remediation-key`, ADR 0006). The others do not see the tool.
- The NetworkPolicy `kagent-only` lets only pods of the namespace `kagent` reach the controller and the agents, since kagent does not check who approves.
- A proposal works once, for 15 minutes, and only for what was dry-run.

## Files
| File | What it is |
|---|---|
| `agents/chart/values.yaml` | The list of agents: description, prompt, allowed tools per MCP server |
| `agents/chart/templates/agents.yaml` | Turns the list into one `ModelConfig` and one `Agent` each |
| `agents/tools/` | The MCP servers with their keys and timeouts, and the NetworkPolicy |
| `agents/prompts/<name>.md` | The prompts. The chart reads them through the link `agents/chart/prompts` |
| `evals/reports.py` | `report_in(text)` takes the last JSON block out of an answer. It repairs nothing |

## Change a prompt or add an agent
Edit the file, run `make test`, commit, push, then `make up PROFILE=agent`. Do not run `make up` while a fault is active, since it resets the shop.

A new agent needs an entry in `values.yaml`, a prompt file, a row in PROJECT §6.1 and its tools in `tests/test_agents_chart.py`. The test compares the exact list, so a tool cannot slip in.

Rules for prompts:
- General knowledge only. No names of services, flags or scenarios, and no mention of the fault tool; a test looks for them. Otherwise the evals would measure the prompt.
- The example in the RCA prompt is about services that do not exist, and must itself be a valid report.
- No word in braces such as `{name}`: kagent takes it for a variable, and every task fails.
- Examples of values that a tool returns are placeholders. A real looking `proposal_id` was copied into an answer, together with the claim that a person had approved it.
- The commander sees an agent's `description` as the description of a tool, so it must say what the request has to hold.
- Every tool has a fixed type of evidence in the prompt. Without that the model made up types such as `topology`, and the report was invalid.

## Try it
```bash
make chaos SCENARIO=S06 DURATION=15m          # in one terminal
kubectl -n kagent port-forward svc/kagent-ui 8080     # ask rca-agent at http://localhost:8080
uv run pytest -m integration tests/integration/test_agents.py -s     # or: S06 and ten tries
uv run pytest -m integration tests/integration/test_incident.py -s   # a whole incident, approved and rejected
```

Give the agent the incident as text, with its start and its alerts, as the test does:
```
Incident inc-1
Started: 2026-12-24T08:31:09Z
Alerts:
- ShopRequestErrors: payment: 20.69% of the requests fail
```

## What agents cannot see
Truth is a file on the Mac. No pod of the agents, their tools or the gateway mounts a directory of the host. The tools server may not read `chaos-mesh` or list all namespaces, and no agent has a free Prometheus query, since Prometheus also holds metrics about `chaos-mesh`. Tests: `tests/test_agents_chart.py`, `tests/integration/test_agents.py`, `tests/integration/test_kagent.py`.

## Limitations
- Every agent also has `ask_user`, a tool that kagent adds by itself; PROJECT §6.1 wants it only for the commander. If an agent uses it, the task waits for an answer (L12).
- Now and then the model writes a tool call as text, and the step is missing (L13).
- One incident makes about 30 requests in 20 seconds; the gateway allows 120 per minute for all kagent agents. So handle one incident at a time.
