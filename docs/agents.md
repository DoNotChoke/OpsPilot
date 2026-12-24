# Agents of OpsPilot

What the agents do and how to change them. How kagent runs agents and how to talk to them over A2A is in `agents/README.md`.

| Agent | Answers | Tools |
|---|---|---|
| `triage-agent` | Four lines: severity, affected services, broken service levels, what is unclear | `get_service_health`, `k8s_get_resources`, `k8s_get_events` |
| `rca-agent` | One or two sentences, then an `RCAReport` as a JSON block (`contracts/rca_report.schema.json`) | `get_topology`, `get_recent_changes`, `search_logs`, `get_trace_exemplars`, `similar_incidents` |

Both can only read. The commander, `remediation-agent` and `postmortem-agent` follow in P1-07 part 2.

## Files
| File | What it is |
|---|---|
| `agents/chart/values.yaml` | The list of agents: description, prompt, allowed tools per MCP server |
| `agents/chart/templates/agents.yaml` | Turns the list into one `ModelConfig` and one `Agent` each |
| `agents/prompts/<name>.md` | The prompts. The chart reads them through the link `agents/chart/prompts` |
| `evals/reports.py` | `report_in(text)` takes the last JSON block out of an answer. It repairs nothing |

## Change a prompt or add an agent
Edit the file, run `make test`, commit, push, then `make up PROFILE=agent`. Do not run `make up` while a fault is active, since it resets the shop.

A new agent needs an entry in `values.yaml`, a prompt file, a row in PROJECT §6.1 and its tools in `tests/test_agents_chart.py`. The test compares the exact list, so a tool cannot slip in.

Rules for prompts:
- General knowledge only. No names of services, flags or scenarios, and no mention of the fault tool; a test looks for them. Otherwise the evals would measure the prompt.
- The example in the RCA prompt is about services that do not exist, and must itself be a valid report.
- Every tool has a fixed type of evidence in the prompt. Without that the model made up types such as `topology`, and the report was invalid.

## Try it
```bash
make chaos SCENARIO=S06 DURATION=15m          # in one terminal
kubectl -n kagent port-forward svc/kagent-ui 8080     # ask rca-agent at http://localhost:8080
uv run pytest -m integration tests/integration/test_agents.py -s     # or: S06 and ten tries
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
