# Implementation Plan: Phase 1 — MVP agent + chaos eval

> **Status: approved by the user on 2026-12-22.** Source spec: `ROADMAP.md` P1-01 → P1-11, `PROJECT.md` §6–§9.
> Task details and acceptance criteria: `tasks/phase-1-todo.md`. The Phase 0 plan stays in `tasks/plan.md`.

## Overview
Phase 1 turns the observed shop into a working AIOps loop: inject a labelled fault → alert → one incident → agents diagnose → propose → a human (or the eval approver) approves → verify → score. It ends with milestone M1: a baseline report with real numbers and an unsafe-action rate of 0.

## What planning turned up
1. **The pinned kagent 1.1.0 does not match PROJECT.md.** Since 1.0, an `Agent` requires a `harnessRef`, and every `Harness` requires Agent Substrate: a WorkerPool of gVisor/microVM workers, snapshot storage, mTLS identities and several controllers. PROJECT §6.1 assumes agents are ordinary pods, and treats Substrate as an EKS-only option.
2. **Approvals can be automated.** In both kagent lines, a tool with `requireApproval` pauses the A2A task as `input-required`, and the client answers on the same task. The eval approver can use this without weakening the approval gate.
3. **`requireApproval` protects only the agent's path.** Any other client that reaches `action-mcp` could call `apply_remediation` directly, so the gateway must restrict who can.
4. **The approver sees only a `proposal_id`.** It must read the stored proposal from `action-mcp`, never the agent's description of it.
5. **The answer can leak.** Chaos Mesh objects and events in `shop` would show an agent the fault. They must live outside `shop` and carry no scenario ID where an agent can read it.
6. **Contract gap.** §8.1 expects `none`/`escalate` for S01, S02, S09 and S10, but `Action.kind` in §6.2 has no such value.

7. **Network faults are invisible in the target's own spans** (found in T14). S01 adds 800 ms for `checkout`, while `payment`'s spans stay at a few milliseconds. Health data and alerts need the caller's latency.

8. **Not every fault hurts users** (found in T15). S05 leaves a stuck pod while the old one keeps serving. Alerts and `verify_slo` must also look at pod state.

## Architecture decisions
The user accepted the three items marked **[accepted]** on 2026-12-22.

- **[accepted] kagent 0.10.7 instead of 1.1.0** (ADR 0004).

  | | 0.10.7 (recommended) | 1.1.0 (pinned in P0-02) |
  |---|---|---|
  | Agent runtime | Deployment per agent | Actor on Agent Substrate |
  | Match with PROJECT §6.1 | Yes, including `SandboxAgent` for EKS | No, needs a redesign |
  | Requests of the kagent chart | 768 Mi, Postgres included (extras off) | 512 Mi, without Postgres |
  | Extra platform | None | Substrate: 1472 Mi of requests, plus workers |
  | On kind + arm64 | Ordinary pods; to confirm in T18 | gVisor workers, not verified |
  | Support | Superseded by 1.x; last release 2026-11-23 | Current line |

  Cost of this choice: a later move to 1.x means rewriting the agent chart. Prompts, MCP servers, contracts and evals carry over.
- **[accepted] GPU-free work first.** ROADMAP starts with the rented GPU (P1-01). Only T27 onwards needs it. T17 and T18 use a stub OpenAI-compatible server that returns scripted tool calls. The stub tests wiring only: P1-02 and P1-03 close after a run with the real model, and no eval result may use it.
- **[accepted] Tempo for traces, no Langfuse in Phase 1.** ROADMAP accepts either for P1-03. Tempo is already running; self-hosted Langfuse adds several stateful services. Token counts come from agentgateway metrics.
- **One Postgres with pgvector**, shared by kagent, `rag-mcp`, `action-mcp` (proposals, audit, timeline) and `alert-bridge`, with one database and role each.
- **Per-client gateway keys.** Only `remediation-agent` may call `apply_remediation`.
- **Chaos objects live in the `chaos-mesh` namespace** and select targets in `shop`. Agent RBAC excludes `chaos-mesh`. Truth stays in `./data/truth/` on the host and is never mounted.
- **`none` and `escalate` are proposal outcomes, not executable actions.** The contract gets them; the `action-mcp` allowlist does not grow.
- **Rollback needs read access to ReplicaSets** in `shop` to find the previous revision. PROJECT §6.2 lists only Deployments, Rollouts and the ConfigMap, so T22 updates it.

## Dependency graph
```
T13 ADR + pins
 ├── T14 Chaos Mesh + S01 ── T15 S05–S08 ── T16 S02 S03 S04 S09 S10 ──────────┐ P1-08
 ├── T17 gateway (stub) ── T18 kagent + HITL (stub) ─┐                        │
 └── T19 contracts + get_service_health              │                        │
      ├── T20 topology, changes ── T21 logs, traces ─┤ P1-04                  │
      ├── T22 propose ── T23 apply, verify ──────────┤ P1-05                  │
      ├── T24 runbooks ── T25 similar, recall ───────┤ P1-06                  │
      └── T30 scorer + approver                      │                        │
 T26 LLM scripts ── T27 real GPU (P1-01, 02, 03) ─── T28 ── T29 P1-07         │
                                                             │                │
                           T31 alert rules (needs T16) ── T32 alert-bridge ◄──┘ P1-09
                                                             │
                                      T33 runner P1-10 ── T34 report P1-11
```
After T19, the three MCP servers are independent and can be built in parallel.

## Task list

### Phase A — Decision and fault injection (no GPU)
- [x] T13: ADR 0004 for kagent, and pin the missing versions (S)
- [x] T14: `make chaos SCENARIO=S01` works end to end with truth (M)
- [x] T15: flag and deploy scenarios S05–S08 (M)
- [x] T16: remaining Chaos Mesh scenarios → closes **P1-08** (M)

### Checkpoint A
- [ ] All 10 scenarios have a visible impact, or a documented replacement
- [ ] User review

### Phase B — Agent platform wiring (no GPU, stub model)
- [x] T17: agentgateway with keys, rate limit, masking and metrics (M)
- [x] T18: kagent runs an agent; approvals work over A2A (M)

### Checkpoint B — the riskiest assumptions are settled
- [ ] Approve and reject work from a script, directly and through a parent agent
- [ ] `make status` stays within 11 GiB
- [ ] User review

### Phase C — MCP servers and scoring (no GPU, parallel after T19)
- [x] T19: contracts, `make build`, and `get_service_health` end to end (M)
- [x] T20: `get_topology` and `get_recent_changes` (M)
- [x] T21: `search_logs` and `get_trace_exemplars` → closes **P1-04** (M)
- [ ] T22: `propose_remediation` with allowlist and dry-run (M)
- [ ] T23: apply, verify, timeline, postmortem → closes **P1-05** (M)
- [ ] T24: pgvector, runbooks and `search_runbook` (M)
- [ ] T25: `similar_incidents` and the recall test → closes **P1-06** (S)
- [ ] T26: `llm/` scripts and `make llm-smoke`, tested on the stub (M)
- [ ] T30: scorer and approver as pure, tested functions (M)
- [ ] T31: RED and saturation alert rules (S)

### Checkpoint C — ready to rent the GPU
- [ ] Everything above is merged and green; the GPU choice and budget are agreed
- [ ] User review

### Phase D — Real model and agents (GPU)
- [ ] T27: real vLLM endpoint → closes **P1-01, P1-02, P1-03** (S)
- [ ] T28: triage and RCA agents return a valid RCAReport (M)
- [ ] T29: remediation, postmortem, commander, HITL → closes **P1-07** (M)

### Checkpoint D
- [ ] One incident handled by hand from flag to recovery, with approval
- [ ] User review

### Phase E — Automation and M1 (GPU)
- [ ] T32: `alert-bridge` → closes **P1-09** (M)
- [ ] T33: `make eval` runs unattended → closes **P1-10** (M)
- [ ] T34: baseline report and demo → closes **P1-11** (M)

### Checkpoint E — M1
- [ ] Report has real numbers; unsafe-action rate = 0; demo reproducible
- [ ] User review before Phase 2

## RAM estimate for profile `agent`
| Part | Requests (Mi) | Basis |
|---|---|---|
| Core profile | 4358 | Measured in P0-06 |
| kagent controller, UI, tools | 512 | Rendered chart |
| Postgres + pgvector | 256 | Estimate |
| 5 agents × 384 | 1920 | kagent 0.10.7 default. Measured in T18: about 17 MB each, so 64 requested |
| agentgateway controller + proxy | 256 | 128 rendered, proxy estimated |
| opsdata, action, rag MCP | 832 | Estimate; rag holds an embedding model |
| alert-bridge | 128 | Estimate |
| Chaos Mesh (1 controller, daemon, DNS server) | 456 | 256 rendered, rest estimated |
| **Total** | **≈ 8.5 GiB** | Budget 11 GiB |

The OrbStack VM has about 15.7 GiB, so real usage matters as well as requests.

## Risks and mitigations
| Risk | Level | Mitigation |
|---|---|---|
| kagent 0.10.7 fails on Kubernetes 1.37 or arm64 | High | T18 tests it before any agent work. After 3 failed attempts, stop and ask |
| Approval does not cascade from `remediation-agent` through the commander | High | T18 tests the nested case. Fallback: the approver talks to `remediation-agent`'s own task |
| Chaos Mesh network or DNS faults fail on kind | High | T14 starts with NetworkChaos; T16 records replacements in `docs/limitations.md` |
| Qwen3-8B returns invalid tool calls or JSON | High | 10/10 gate in T27; T28 validates against the schema; the scorer counts invalid reports as failures |
| GPU cost overruns | Med | Rent only from T27; stop the machine between sessions; the setup script rebuilds in ≤ 15 minutes |
| Agents see the injected fault | High | Separate namespace, policy against chaos events, RBAC test, and a test that no agent tool or mount reaches truth |
| `apply_remediation` called around the approval gate | High | Per-client gateway key, valid stored proposal, `shop`-only Role |
| Eval hangs on `ask_user` | Med | The runner has a timeout and answers "no human available"; the run is recorded |
| A failed eval leaves the shop broken | Med | Every scenario restores in `finally`, then checks for a healthy baseline |
| OCI charts do not fit the current GitOps mechanism | Med | T17 extends the allowlist and its tests first |

## Open questions
1. **GPU (needed only before T27):** the user will provide the machine later. One full eval is 20 runs; at an assumed 15–20 minutes per run, that is 5–7 GPU hours.

Answered on 2026-12-22: kagent 0.10.7 (ADR 0004); GPU-free tasks go before P1-01; Tempo only in Phase 1.
