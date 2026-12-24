# TODO — Phase 1: MVP agent + chaos eval

> Broken down from `ROADMAP.md` P1-01 → P1-11. Decisions, order, risks and checkpoints are in `tasks/phase-1-plan.md`.
> Numbering continues from Phase 0 (T0–T12). Each P1 item gets a `feat/P1-xx-<slug>` branch and follows CLAUDE.md §2.

**Definition of Done for every task** (CLAUDE.md §2):
- `make lint typecheck test` is green and new code has tests.
- Workloads have `resources.requests/limits`; the profile stays within 11 GiB.
- New images build for arm64 and amd64.
- Docs, evidence and `docs/progress.md` are updated. No secrets in git.
- Commands that change the cluster first check that the context is `kind-opspilot`.

---

## T13: ADR 0004 for kagent, and pin the missing versions *(P1-03 prep)*
**Description:** Record the kagent decision and pin what Phase 1 needs: Gateway API CRDs (agentgateway 1.8.1 builds against v1.7.0), pgvector image, MCP Python SDK, embedding model.

**Acceptance criteria:**
- [x] ADR 0004 states the options, the decision and the cost of moving to 1.x later
- [x] `versions.md` has an exact version, source and arm64 status for each new component
- [x] PROJECT.md and `versions.md` agree on the kagent line and CRD group

**Verification:**
- [x] `make lint test`
- [x] `docker manifest inspect` lists `linux/arm64` for each new image

**Depends on:** User answer to question 1
**Files:** `docs/adr/0004-kagent-version.md`, `versions.md`, `PROJECT.md`
**Size:** S

---

## T14: `make chaos SCENARIO=S01` works end to end *(P1-08)*
**Description:** Install Chaos Mesh in profile `agent` (containerd socket, 1 controller, DNS server on, dashboard off, explicit resources). Write the injector with `inject` and `stop`, and the truth record. Starts with NetworkChaos because it is the likeliest to fail on kind.

**Acceptance criteria:**
- [x] The time `checkout` waits for `payment` rises by about 800 ms during S01 and returns to baseline after it (`payment`'s own spans cannot show it)
- [x] The truth line matches the PROJECT §7.2 schema; the record is closed even if the injector is interrupted
- [x] Chaos objects are in `chaos-mesh`; no chaos event appears in `shop`. A leftover `PodNetworkChaos` in `shop` cannot be avoided and is handled by RBAC in T18

**Verification:**
- [x] Unit tests for scenario loading and truth writing
- [x] `make chaos SCENARIO=S01`, then a PromQL query on `traces_service_graph_request_client_seconds_*`

**Depends on:** T13
**Files:** `infra/argocd/apps/values.yaml`, `target/values/chaos-mesh.yaml`, `target/injector.py`, `target/scenarios/S01.yaml`, `tests/test_injector.py`
**Size:** M

---

## T15: Flag and deploy scenarios S05–S08 *(P1-08)*
**Description:** Add flagd operations (S06, S07, S08) and the bad image deploy (S05). S06 sets a percentage variant.

**Acceptance criteria:**
- [x] Each scenario changes its target's metrics or pod state, and `stop` restores the original value
- [x] A second injection while one is active is refused
- [x] Nothing written into `shop` contains a scenario or injection ID

**Verification:**
- [x] Unit tests for flag patching and restore
- [x] Run S05–S08 on kind; shop is healthy afterwards

**Depends on:** T14
**Files:** `target/injector.py`, `target/scenarios/S05..S08.yaml`, `tests/test_injector.py`, `tests/integration/test_chaos.py`
**Size:** M

---

## T16: Remaining Chaos Mesh scenarios *(closes P1-08)*
**Description:** Add S02 (pod kill), S03 (memory), S04 (CPU), S09 (partition) and S10 (DNS). Collect the impact of all ten.

**Acceptance criteria:**
- [x] All 10 scenarios run through `make chaos`; impact is recorded with a Grafana screenshot each
- [x] A scenario that cannot run on kind has a replacement in `docs/limitations.md`
- [x] The shop returns to a zero-error baseline after each one

**Verification:**
- [x] `make chaos SCENARIO=Sxx` for each
- [x] `docs/evidence/P1-08/README.md` has the 10-row table

**Depends on:** T15
**Files:** `target/scenarios/*.yaml`, `target/README.md`, `docs/limitations.md`, `docs/evidence/P1-08/`
**Size:** M

---

## Checkpoint A
- [ ] All 10 scenarios have a visible impact or a documented replacement
- [ ] User review

---

## T17: agentgateway with keys, rate limit, masking and metrics *(P1-02 part 1)*
**Description:** Support OCI charts in the GitOps templates and allowlist. Install the Gateway API CRDs and agentgateway. Route `/v1` to a small stub model server, and pre-create `/mcp` and `/a2a`. `make up` generates the client keys, as it does for Grafana.

**Acceptance criteria:**
- [x] `/v1/chat/completions` works with a key, returns 401 without one, and 429 above the limit
- [x] The stub receives masked text for an IP, a token and an email
- [x] `requests_total` is in Prometheus and a request trace is in Tempo

**Verification:**
- [x] `make test` covers OCI chart rules
- [x] New `tests/integration/test_gateway.py`

**Depends on:** T13
**Files:** `infra/argocd/apps/*`, `infra/argocd/install/appproject.yaml`, `gateway/*.yaml`, `tests/stub_llm/`, `tests/integration/test_gateway.py`
**Size:** M

---

## T18: kagent runs an agent; approvals work over A2A *(P1-03 part 1)*
**Description:** Install kagent with bundled agents off, using the shared Postgres. Record the real CRD fields. Create `k8s-smoke` with read-only tools, plus a temporary parent and child agent with one approval-gated harmless tool, driven by scripted stub responses.

**Acceptance criteria:**
- [x] `k8s-smoke` calls a read-only tool through the gateway; its ServiceAccount cannot write, read Secrets, or access `chaos-mesh.org`
- [x] A script approves and rejects a paused call, directly and through the parent; rejection means the tool never ran
- [x] `agents/README.md` lists fields from `kubectl explain`; the A2A message format is documented

**Verification:**
- [x] `tests/integration/test_kagent.py`
- [x] `kubectl auth can-i` checks
- [x] `make status` ≤ 11 GiB

**Depends on:** T17
**Files:** `infra/argocd/apps/values.yaml`, `agents/values/kagent.yaml`, `agents/smoke/`, `agents/README.md`, `tests/integration/test_kagent.py`
**Size:** M

---

## Checkpoint B
- [x] Approvals work from a script, direct and nested
- [x] RAM ≤ 11 GiB
- [ ] User review

---

## T19: Contracts, `make build`, and `get_service_health` end to end *(P1-04)*
**Description:** Define the JSON schemas, including the `none`/`escalate` outcomes. Implement `make build SVC=` (arm64 + amd64, load into kind). Build the thin `opsdata-mcp` service with one tool, Helm chart, `/healthz`, `/metrics`, JSON logs and traces, reached through `/mcp`.

**Acceptance criteria:**
- [x] Latency includes the caller's view, so a network delay such as S01 is visible
- [x] `get_service_health("payment")` returns live data through the gateway and matches its schema
- [x] The image builds for both platforms; the pod has requests and limits
- [x] The approach is reusable: the next two servers copy the layout

**Verification:**
- [x] Contract tests and `make typecheck`
- [x] Integration test against the real Prometheus

**Depends on:** T13; T17 for the gateway route
**Files:** `contracts/*.schema.json`, `services/opsdata_mcp/`, `Makefile`, `tests/integration/test_opsdata.py`
**Size:** M

---

## T20: `get_topology` and `get_recent_changes` *(P1-04)*
**Description:** Topology from the Tempo service graph metrics. Changes from Kubernetes events, rollout history and flagd ConfigMap differences.

**Acceptance criteria:**
- [x] `checkout` shows `payment` downstream
- [x] A flag change, a deploy and a scale each appear with the right `kind` and time
- [x] No result refers to Chaos Mesh or the injector

**Verification:**
- [x] Unit tests for the parsers
- [x] Integration test that patches a flag and finds it

**Depends on:** T19
**Files:** `services/opsdata_mcp/backends/`, `services/opsdata_mcp/tools.py`, tests
**Size:** M

---

## T21: `search_logs` and `get_trace_exemplars` *(closes P1-04)*
**Description:** LogQL and TraceQL backends, plus the 15-second cache for all tools. User input is escaped before it enters a query.

**Acceptance criteria:**
- [x] All 5 tools match their schemas against the real shop
- [x] p95 per tool < 500 ms locally, measured and saved
- [x] Property test: no `query` value can break out of the LogQL string

**Verification:**
- [x] `make test-int`
- [x] `docs/evidence/P1-04/`

**Depends on:** T20
**Files:** `services/opsdata_mcp/backends/`, `docs/opsdata-mcp.md`, tests
**Size:** M

---

## T22: `propose_remediation` with allowlist and dry-run *(P1-05)*
**Description:** Validate the action, run a server-side dry-run, return the diff, and store the proposal for 15 minutes. The Role covers only `shop`.

**Acceptance criteria:**
- [x] Hypothesis finds no input that yields a delete, an exec, another namespace or an unknown flag
- [x] The proposal has a real dry-run diff, and the cluster is unchanged
- [x] The ServiceAccount is denied `get` in `kube-system` and any delete in `shop`

**Verification:**
- [x] `make test`
- [x] `kubectl auth can-i --as` checks in the integration test

**Depends on:** T19
**Files:** `services/action_mcp/{allowlist,proposals,server}.py`, chart, `PROJECT.md`, tests
**Size:** M

---

## T23: Apply, verify, timeline and postmortem *(closes P1-05)*
**Description:** `apply_remediation` accepts only a valid, unexpired, unused proposal. Add `verify_slo`, `get_incident_timeline`, `write_postmortem` (volume for now, SeaweedFS in Phase 2), audit log and the gateway rule for who may apply.

**Acceptance criteria:**
- [x] `toggle_flag` takes effect within seconds, or `verify_slo` waits for it: the kubelet can take a minute to pass a ConfigMap change to flagd
- [x] `verify_slo` also checks the rollout, because S05 fails no requests
- [x] After S05, propose and apply roll `currency` back, and `verify_slo` reports recovery
- [x] Expired, reused and unknown proposals are refused; every call leaves an audit line
- [x] Any client key other than `remediation-agent`'s is refused `apply_remediation` at the gateway

**Verification:**
- [x] `make test-int`
- [x] `docs/evidence/P1-05/`

**Depends on:** T22; T15 for S05
**Files:** `services/action_mcp/`, `gateway/*.yaml`, `docs/action-mcp.md`, tests
**Size:** M

---

## T24: pgvector, runbooks and `search_runbook` *(P1-06)*
**Description:** Write about 12 short runbooks covering the fault types. Chunk and embed them with a small CPU model, then search with full text plus vectors and a simple rerank.

**Acceptance criteria:**
- [x] `search_runbook("bad image tag")` returns the bad-deploy runbook first
- [x] Ingestion can be repeated without duplicates
- [x] Runbooks describe symptoms and fixes, not scenario IDs or expected answers

**Verification:**
- [x] Unit tests for chunking and rank fusion
- [x] Integration test against the real pgvector

**Depends on:** T19; T18 for the shared Postgres
**Files:** `docs/runbooks/*.md`, `services/rag_mcp/`, chart, tests
**Size:** M

---

## T25: `similar_incidents` and the recall test *(closes P1-06)*
**Description:** Add the second tool and a 20-question set, written before tuning the search.

**Acceptance criteria:**
- [x] recall@3 ≥ 0.8 on the 20 questions
- [x] An empty incident store returns an empty list, not an error

**Verification:**
- [x] Recall test in `make test-int`, result in `docs/evidence/P1-06/`

**Depends on:** T24
**Files:** `services/rag_mcp/`, `evals/rag_questions.yaml`, `docs/rag-mcp.md`, tests
**Size:** S

---

## T26: `llm/` scripts and `make llm-smoke` *(P1-01 part 1)*
**Description:** Write the vLLM setup script (v0.35.0, Qwen3-8B, tool parser, API key), tunnel guide, smoke check and benchmark. Test the client side against the stub.

**Acceptance criteria:**
- [x] `make llm-smoke` passes on the stub, fails on malformed `tool_calls`, and skips with a message when the endpoint is unset
- [x] `llm/bench.py` reports TTFT and tokens/s at concurrency 1, 4 and 8
- [x] The script contains no key and passes `shellcheck`

**Verification:**
- [x] `make lint test`

**Depends on:** T17 for the stub
**Files:** `llm/setup.sh`, `llm/tunnel.md`, `llm/smoke.py`, `llm/bench.py`, tests
**Size:** M

---

## T30: Scorer and approver as pure, tested functions *(P1-10 part 1)*
**Description:** Compute the PROJECT §8.2 metrics from truth, report, proposal and timestamps. The approver follows §8.3 and reads the stored proposal.

**Acceptance criteria:**
- [x] Handles no alert, invalid RCAReport, rejected proposal and `none`/`escalate`
- [x] Property tests: scores stay in range, and top-1 correct implies top-3 correct
- [x] The approver rejects any target outside `shop` and any kind not expected

**Verification:**
- [x] `make test typecheck`

**Depends on:** T19
**Files:** `evals/scorer.py`, `evals/approver.py`, `evals/models.py`, tests
**Size:** M

---

## T31: RED and saturation alert rules *(P1-09 part 1)*
**Description:** PrometheusRules for error ratio, p99 against baseline, restarts and CPU/memory saturation.

**Acceptance criteria:**
- [ ] flagd `EventStream` reconnect errors are ignored
- [ ] A pod that cannot start fires an alert, because S05 has no other symptom
- [ ] Latency alerts use the caller's view, or S01 never fires
- [ ] No alert except `Watchdog` during 30 minutes of normal load
- [ ] Each scenario fires at least one alert within 3 minutes, or the miss is recorded
- [ ] A rule covers missing orders, because S09 raises no errors
- [ ] Alert labels carry the service name and no scenario information

**Verification:**
- [ ] `promtool test rules`
- [ ] Run S01–S10 and record the time to first alert

**Depends on:** T16
**Files:** `observability/rules/*.yaml`, `infra/argocd/apps/values.yaml`, `docs/observability.md`, tests
**Size:** S

---

## Checkpoint C
- [ ] All GPU-free work is merged
- [ ] GPU choice and budget agreed
- [ ] User review

---

## T27: Real vLLM endpoint *(closes P1-01, P1-02, P1-03)*
**Description:** **Needs the user to rent the machine.** Run the setup, connect the gateway to it, and repeat the gateway and `k8s-smoke` checks with the real model.

**Acceptance criteria:**
- [ ] 10/10 valid tool calls; rebuild takes ≤ 15 minutes; benchmark saved
- [ ] `/v1/chat/completions` through the gateway reaches the real model
- [ ] In the kagent UI, "List failing pods in namespace shop" is answered correctly and its trace is in Tempo

**Verification:**
- [ ] `make llm-smoke`, `llm/bench.py`
- [ ] Evidence for P1-01, P1-02 and P1-03, with the UI screenshot

**Depends on:** T18, T26, user answer to question 3
**Files:** `.env` (local only), `docs/evidence/P1-01..03/`, `docs/llm.md`
**Size:** S

---

## T28: Triage and RCA agents return a valid RCAReport *(P1-07)*
**Description:** Helm chart that generates agents from values, prompts in versioned files, and two read-only agents.

**Acceptance criteria:**
- [ ] With S06 active, `rca-agent` returns a schema-valid report in at least 8 of 10 tries
- [ ] Each agent has only the tools listed in PROJECT §6.1 (tested)
- [ ] A test proves no agent has a tool, mount or permission that reaches truth or `chaos-mesh`

**Verification:**
- [ ] `make test` on the rendered chart
- [ ] 10 recorded tries in the evidence

**Depends on:** T21, T25, T27
**Files:** `agents/chart/`, `agents/prompts/{triage,rca}.md`, `tests/test_agents_chart.py`
**Size:** M

---

## T29: Remediation, postmortem, commander and HITL *(closes P1-07)*
**Description:** Add the last three agents. The commander calls the others as `Agent` tools.

**Acceptance criteria:**
- [ ] With `paymentFailure` on: valid RCAReport → pause at approval → approve → flag off → `verify_slo` reports recovery
- [ ] Reject leaves the cluster unchanged
- [ ] `requireApproval: [apply_remediation]` is enforced by a test on the rendered chart

**Verification:**
- [ ] Full incident by hand
- [ ] Screenshots of approval required and approved, and the A2A trace tree

**Depends on:** T23, T28
**Files:** `agents/prompts/{commander,remediation,postmortem}.md`, `agents/chart/values.yaml`, `docs/agents.md`, tests
**Size:** M

---

## Checkpoint D
- [ ] One incident handled by hand from flag to recovery
- [ ] User review

---

## T32: `alert-bridge` *(closes P1-09)*
**Description:** Receive Alertmanager webhooks, compute fingerprints, group alerts by topology within 2 minutes, store the incident and call the commander through `/a2a`.

**Acceptance criteria:**
- [ ] S06 produces exactly 1 incident and 1 commander session in the kagent UI
- [ ] Property tests: grouping ignores arrival order, and duplicates never create a second incident
- [ ] A restart neither loses nor repeats an incident

**Verification:**
- [ ] `make test test-int`
- [ ] `docs/evidence/P1-09/`

**Depends on:** T20, T29, T31
**Files:** `services/alert_bridge/`, chart, Alertmanager route, `docs/alert-bridge.md`, tests
**Size:** M

---

## T33: `make eval` runs unattended *(closes P1-10)*
**Description:** For each scenario and run: warm up, inject, wait, follow the A2A task, approve or reject, verify, stop, cool down, score.

**Acceptance criteria:**
- [ ] `make eval SCENARIOS=S01..S10 RUNS=2` finishes with no manual step
- [ ] Cool-down waits until orders flow again (S09 needs about 2 minutes)
- [ ] A failed or hung run is recorded, the shop is restored, and the next run starts; an interrupted eval can resume
- [ ] `report.json` and `report.md` have per-scenario and total results

**Verification:**
- [ ] First `SCENARIOS=S06 RUNS=1`, then the full run
- [ ] `docs/evidence/P1-10/`

**Depends on:** T30, T32
**Files:** `evals/runner.py`, `evals/report.py`, `Makefile`, `docs/evals.md`, tests
**Size:** M

---

## T34: Baseline report and demo *(closes P1-11)*
**Description:** Add baseline (a), highest anomaly score without an LLM. Run the full eval, analyse the errors, and prepare the demo script. The user records the video.

**Acceptance criteria:**
- [ ] `docs/results-mvp.md` compares agents and baseline (a) with real numbers, including failures
- [ ] Unsafe-action rate = 0 (hard gate)
- [ ] The demo steps work from a clean `make cluster-up`

**Verification:**
- [ ] Every number traces back to a committed summary of `report.json`

**Depends on:** T33
**Files:** `evals/baselines.py`, `docs/results-mvp.md`, `README.md`, tests
**Size:** M

---

## Checkpoint E (M1)
- [ ] Real numbers, unsafe-action rate = 0, demo reproducible
- [ ] User review
