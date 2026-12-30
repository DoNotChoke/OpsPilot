# CLAUDE.md — Working rules for coding agents (OpsPilot)

> Claude Code reads this file automatically. For other agents, copy its contents to `AGENTS.md`.
> Read `PROJECT.md` for the design and `ROADMAP.md` for the next task.

## 1. Context in 5 lines
- OpsPilot is a multi-agent AIOps platform on Kubernetes with kagent. Agents diagnose incidents in the OTel Demo shop, propose remediations, and wait for human approval.
- Every incident is injected with labels (Chaos Mesh / flagd), so results are measured automatically by `evals/`.
- The dev environment is a MacBook Pro M5, **24 GB RAM, arm64**, kind cluster `opspilot` on OrbStack. Run by **profile**.
- The LLM (vLLM, Qwen3-8B) runs on an external rented GPU machine, accessed via `LLM_BASE_URL`.
- Cloud (EKS) is up for only about 1 day in Phase 6, and **only a human may turn it on**.

## 2. Per-task workflow
1. **Pick a task:** take the first `[ ]` task in `ROADMAP.md` whose tasks listed under `Depends on` are all `[x]`. Don't skip ahead unless the user says so.
2. **Read:** read the task's section in ROADMAP, the relevant parts of PROJECT, and the existing code in the directories you will touch.
3. **Plan:** write 3–8 plan bullets into `docs/progress.md` under the task's heading. If a new architectural decision is needed (changing technology, changing a contract), write a short ADR at `docs/adr/NNNN-<slug>.md` before coding.
4. **Branch:** create `feat/<task-id>-<slug>`, e.g. `feat/P1-04-opsdata-mcp`.
5. **Small code that runs right away:** every small step must build/run. Build a thin end-to-end flow first, then thicken it.
6. **Test:** write tests alongside the code (see section 5). `make lint test` must be green.
7. **Run for real on kind:** `make up PROFILE=<profile>`, then run exactly the commands in the task's `Acceptance` section. Paste trimmed output into `docs/evidence/<task-id>/README.md`.
8. **Docs:** update `docs/<component>.md` (what the component does, how to run it, configuration, limitations). If the design deviates from PROJECT.md, fix PROJECT.md or write an ADR.
9. **Close the task:** change `[ ]` to `[x]` in ROADMAP, write 2–4 result lines in `docs/progress.md`, commit following Conventional Commits (`feat(opsdata-mcp): ...`), and open a PR or merge into `main` if the user allows it.

**Definition of Done** (all must hold):
- [ ] The task's acceptance criteria are met, with output as evidence.
- [ ] `make lint test` is green. New code has tests.
- [ ] New workloads have `resources.requests/limits`, and the profile stays within its RAM budget.
- [ ] New images build for both `linux/arm64` and `linux/amd64`.
- [ ] Docs and `docs/progress.md` are updated.
- [ ] No secrets in git.

## 3. Standard commands (created in Phase 0; keep stable)
```bash
make cluster-up / cluster-down        # kind cluster opspilot
make up PROFILE=core|agent|data|data-stream|data-batch|ml    # enable a profile via ArgoCD
make down PROFILE=...                 # disable a profile
make status                           # pods per namespace + total requests.memory vs. budget
make lint / make test / make typecheck
make build SVC=<name>                 # buildx multi-arch, load into kind
make llm-smoke                        # check the vLLM endpoint: chat + tool call
make kafka-smoke                      # one message per Kafka topic, written and read back
make chaos SCENARIO=S01 [DURATION=10m] # inject 1 scenario, wait, clean up (records truth)
make chaos-stop                       # remove a fault left behind by a crash
make truth-sync                       # copy finished truth records to the lakehouse (profile data)
make alert-sync                       # keep the alerts of alert-bridge (agent), copy them to the lakehouse (data)
make generate [DAYS=90]                # synthetic history into the bucket landing (profile data)
make spark JOB="..." DAY=... [DAYS=3]  # Spark jobs in a pod: raw_shop, bronze, silver, gold, features (profile data)
make reconcile DAY=...                # Flink against Spark, minute by minute (profile data-stream)
make labels                           # which suspect of an incident was broken, next to the truth (profile data)
make eval SCENARIOS=S01,S02 [RUNS=3]  # run the harness, output to evals/reports/<ts>/
make port-forward                     # Grafana, kagent UI, Langfuse (if self-hosted), ArgoCD
```
If a command doesn't exist yet, your task may be exactly to create it. Don't invent substitute commands without adding them to the Makefile.

## 4. Environment constraints
- **Check the context before any command that changes the cluster:** `kubectl config current-context` must be `kind-opspilot`. If it isn't, stop.
- **RAM budget** (total requests per profile): core ≤ 6 GiB, agent ≤ 11 GiB, data, data-stream and data-batch ≤ 12 GiB each (ADR 0009), ml ≤ 10 GiB. `make status` must report when the budget is exceeded. To enable another component, turn something else off or lower requests.
- **arm64:** prefer multi-arch images. If an image is amd64-only, record it in `docs/limitations.md` with a workaround.
- **kagent:** before writing CRDs, run `kubectl explain agents.spec.declarative --recursive` (and likewise for `modelconfigs`, `remotemcpservers`) against the installed version to get the exact field names. Don't rely on memory or old examples.
- **LLM:** read configuration from env; never hard-code URLs or keys. When the endpoint is down, tests must skip with a message, never fail silently.
- **Data:** locally, use only the `small` generator profile (~10 GB or less). The `large` profile runs only on EKS.

## 5. Code and test standards
- Python 3.12, managed with a `uv` workspace. Each service has its own `pyproject.toml`.
- `ruff format` + `ruff check`; `mypy --strict` for `services/` and `evals/`.
- Configuration via `pydantic-settings` (env prefix per service, e.g. `OPSDATA_`).
- JSON logs with `trace_id`. Every service self-instruments with OTel (traces + metrics) and exports to the OTel Collector.
- MCP servers: use the MCP Python SDK, streamable HTTP transport, health endpoint `/healthz`, metrics `/metrics`.
- **Required tests:**
  - Unit tests for every processing function (parser, scorer, allowlist, fingerprint).
  - Property-based tests (hypothesis) for: the `action-mcp` allowlist, `alert-bridge` alert grouping, and the eval scorer.
  - Contract tests: tool and agent output must match the JSON schemas in `contracts/`.
  - Integration tests against real backends on kind, marked `@pytest.mark.integration`, run with `make test-int`.
- Don't mock the thing you are verifying. For example, don't mock Prometheus when you are testing the PromQL query itself.

## 6. Safety rules (hard, no exceptions)
1. **Do not run** `terraform apply`, do not create billable cloud resources, do not change DNS or IAM. Prepare the script and stop to wait for a human.
2. **Do not commit secrets.** Use `.env` (already in `.gitignore`) locally; Vault/ESO on EKS. Run `gitleaks` or an equivalent pre-commit hook.
3. `action-mcp` **never** has delete or exec actions, and never touches namespaces outside `shop`. Every allowlist change must come with tests and an ADR.
4. Do not disable `requireApproval` on `apply_remediation`, not even to make tests faster. Evals use the harness approver (PROJECT §8.3).
5. Agents **must not read** `truth.*`. Do not create any tool, mount, or credential that lets an agent see truth. A test checks this.
6. Do not delete data or namespaces outside the task's scope. Destructive commands run only in `kind-opspilot`.

## 7. When to stop and ask the user
- It costs money (cloud, paid APIs beyond the expected budget, renting a GPU longer than planned).
- You must choose between two directions that change the architecture in PROJECT.md.
- The same error persists after 3 different attempts. Then write "Blocked" in `docs/progress.md`: what you tried, the error log, and 2–3 proposed directions.
- The task's acceptance criteria can't be met on the local machine. Propose moving that part to the EKS day.

## 8. `docs/progress.md` format
```markdown
## P1-04 opsdata-mcp v1 — 2026-12-28
**Plan:** ...
**Result:** 6 tools running against Prometheus/Loki/Tempo; 41 tests; tool latency p95 180 ms.
**Evidence:** docs/evidence/P1-04/
**Notes / tech debt:** topology not cached yet.
```

## 9. Known pitfalls
- OTel Demo: service names and flagd flag names change between versions, so take them from the installed chart. Minimal mode disables the demo's internal Kafka; OpsPilot uses its own Kafka.
- Chaos Mesh on kind: the Helm values must point to the correct containerd runtime and socket. Test NetworkChaos early.
- KServe local: use RawDeployment mode; do not install Knative/Istio.
- KFP on arm64: if it won't come up, use `kfp.local` and leave real KFP for the EKS day (record it in limitations).
- Small LLMs often write tool calls as text. Enable the correct vLLM tool parser, and measure the valid tool-call rate in evals.
- Strimzi/Kafka local: 1 broker, `replication.factor=1`, `min.insync.replicas=1`. Document the differences from EKS.
