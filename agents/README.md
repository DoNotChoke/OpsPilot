# Agents

kagent 0.10.7 runs the agents (ADR 0004). Part of profile `agent`, namespace `kagent`.

| What | Where |
|---|---|
| kagent: controller, UI, Kubernetes tools | `agents/values/kagent.yaml` |
| The five agents of OpsPilot: what they do and how to change them is in `docs/agents.md` | `agents/chart/`, prompts in `agents/prompts/` |
| Database, shared with later components | `infra/k8s/postgres/` |
| `k8s-smoke`: read-only questions about the shop, answered by the real model | `agents/smoke/k8s-smoke.yaml` |
| `stub-smoke`: the same tools, for tests on the stub model | `agents/smoke/stub.yaml` |

An agent is an `Agent` object. The controller turns it into a Deployment, a Service and a ServiceAccount of the same name. The agent calls the model through the gateway, and tools through an MCP server.

```bash
kubectl -n kagent get agents,remotemcpservers,modelconfigs
kubectl -n kagent port-forward svc/kagent-ui 8080     # http://localhost:8080
```

`make up PROFILE=agent` creates four Secrets and keeps existing values: `postgres-roles` (a password per role), `kagent-database` (URL for the controller), `kagent-model` (kagent's gateway key) and `remediation-key` (the only gateway key that may apply a change).

## What an agent may do
Kubernetes calls are made by the tools server, so the ServiceAccount `kagent-tools` sets the limit for every agent that uses it:
- read-only, in the namespaces `shop` and `kagent` only;
- no Secrets, no `exec`, nothing from `chaos-mesh.org` (L4);
- the server itself also runs with `--read-only` and only its `k8s` tools.

The ServiceAccounts of the agents have no permissions at all. `tests/integration/test_kagent.py` checks all of this with `kubectl auth can-i`.

## CRD fields
From `kubectl explain` on the installed version, API `kagent.dev/v1alpha2`. Only what OpsPilot needs; run the command again after an upgrade.

**`Agent.spec`**: `kubectl explain agents.spec.declarative --recursive`

| Field | Meaning |
|---|---|
| `type` | `Declarative` or `BYO` (own image) |
| `description` | Shown to a parent agent as the tool description |
| `declarative.runtime` | `go` (default) or `python` |
| `declarative.modelConfig` | Name of a `ModelConfig` |
| `declarative.systemMessage`, `systemMessageFrom.{type,name,key}` | Prompt, inline or from a ConfigMap or Secret |
| `declarative.stream` | Stream the model's answer; off by default |
| `declarative.tools[].type` | `McpServer` or `Agent` |
| `declarative.tools[].mcpServer.{apiGroup,kind,name,namespace}` | The MCP server |
| `declarative.tools[].mcpServer.toolNames` | Allowlist of its tools |
| `declarative.tools[].mcpServer.requireApproval` | Tools that pause for a human; each must also be in `toolNames` |
| `declarative.tools[].agent.{name,namespace}` | A child agent |
| `declarative.tools[].isolateSessions` | A new child session for every call. We always set it, see Limitations |
| `declarative.context.compaction`, `memory` | Shorten long conversations; long-term memory |
| `declarative.deployment.{resources,env,labels,serviceAccountName,replicas}` | The agent's pod. Without `resources` it requests 384 Mi |
| `declarative.a2aConfig.skills[]` | Skills listed in the agent card |

**`ModelConfig.spec`**: `provider`, `model`, `apiKeySecret`, `apiKeySecretKey`, `defaultHeaders`, `openAI.{baseUrl,temperature,maxTokens,timeout,seed,reasoningEffort,apiFormat}`. `temperature` is a string.

**`RemoteMCPServer.spec`**: `url` and `description` (both required), `protocol` (`STREAMABLE_HTTP` or `SSE`), `headersFrom[]`, `timeout`, `sseReadTimeout`, `terminateOnClose`, `allowedNamespaces`.

## Talking to an agent over A2A
The controller serves every agent at `http://kagent-controller.kagent:8083/api/a2a/<namespace>/<agent>/` as JSON-RPC, method `message/send`. `tests/integration/a2a.py` is a small client.

**1. Ask.**
```json
{"jsonrpc": "2.0", "id": 1, "method": "message/send", "params": {"message": {
  "kind": "message", "messageId": "<uuid>", "role": "user",
  "parts": [{"kind": "text", "text": "..."}]}}}
```
The result is a task. `status.state` is `completed`, `failed` or `input-required`; the answer is in `artifacts[].parts[]`.

**2. A call needs approval.** The state is `input-required`, and `status.message.parts[]` has one entry per waiting call:
```json
{"kind": "data", "data": {"name": "adk_request_confirmation", "id": "...", "args": {
  "originalFunctionCall": {"name": "apply_remediation", "args": {"proposal_id": "..."}, "id": "<call id>"},
  "toolConfirmation": {"hint": "...", "confirmed": false, "payload": null}}}}
```
If the call belongs to a **child agent**, `originalFunctionCall` is the call to the child, and the child's own call is in `toolConfirmation.payload.hitl_parts[].originalFunctionCall`. An approver must check that one.

**3. Decide.** Send a message with the task's `taskId` and `contextId`, to the agent that was asked first:
```json
{"kind": "data", "data": {"decision_type": "approve"}}
```
`reject` works the same way and may add `"rejection_reason": "..."`, which the model then sees. Only this structured part counts; the word "approve" in a text does not. For several waiting calls use `"decision_type": "batch"` with `"decisions": {"<call id>": "approve", ...}`; for a child's calls, the ids are the ones in `hitl_parts`.

**4. Reject at the child too.** The parent passes an approval on to the child, but not a rejection: the parent's task ends, while the child's task stays `input-required` and could still be approved later. So send the rejection to the child first, with `task_id` and `context_id` from `toolConfirmation.payload`, then to the parent. `decide` in `tests/integration/a2a.py` does this. kagent's own documentation says otherwise; the Go runtime behaves as described here.

Names of tools as the model sees them: an MCP tool keeps its name, a child agent becomes `<namespace>__NS__<agent>` with underscores, for example `kagent__NS__rca_agent`.

## Limitations
- Traces hold the full prompts and answers of the agents, unmasked: the gateway masks later, on the way to the model. Tempo is only reachable inside the cluster.
- **Rejecting in the kagent UI** leaves the child's task open, as described above (L5).
- The controller does not check who sends a decision. The NetworkPolicy `kagent-only` lets only pods of its own namespace reach it (L6).
- By default all calls of a parent share one session of the child, also in different conversations, so an agent would remember earlier incidents. Set `isolateSessions: true`.
- A new Postgres role is created only on an empty volume. On an existing one run `kubectl -n postgres exec postgres-0 -- bash /docker-entrypoint-initdb.d/roles.sh`.
