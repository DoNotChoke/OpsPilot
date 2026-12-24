# Gateway (agentgateway)

One entry point for model, tool and agent traffic. Part of profile `agent`, namespace `agentgateway`.

| Path | Goes to | State |
|---|---|---|
| `/v1` | The model, OpenAI chat completions | Qwen3-8B on the GPU machine, see `docs/llm.md` |
| `/stub/v1` | The stub model | For tests that need fixed answers, also without a GPU |
| `/mcp/opsdata` | `opsdata-mcp` | Works, see `docs/opsdata-mcp.md` |
| `/mcp/action` | `action-mcp` | Works, see `docs/action-mcp.md` |
| `/mcp/rag` | `rag-mcp` | Works, see `docs/rag-mcp.md` |
| `/mcp/...` | Anything else | Answers 503 |
| `/a2a/incident-commander` | The commander, through the kagent controller | Works, only for `alert-bridge`, see `docs/alert-bridge.md` |
| `/a2a/...` | Other agents | Answers 503 |

## How it works
Everything is Kubernetes objects in git:

| What | Where |
|---|---|
| Gateway API CRDs | `gateway/crds/` |
| Control plane (Helm chart) | `gateway/values/agentgateway.yaml` |
| Proxy, its size and port | `gateway/config/gateway.yaml` |
| Routes | `gateway/config/routes.yaml` |
| Backend `model` and its key | Made by `make up PROFILE=agent` from `LLM_*` in `.env` (`model_objects` in `scripts/gitops.py`) |
| Keys, rate limit, masking, telemetry | `gateway/config/policies.yaml` |
| Stub model | `tests/stub_llm/` |

Keys and the rate limit are attached to the Gateway itself, so they also apply to every route added later.

**Keys.** Each client has its own: `kagent`, `remediation-agent`, `alert-bridge`, `evals` and `test`. `make up PROFILE=agent` creates them in the Secret `gateway-clients` and never changes existing ones. The list is `GATEWAY_CLIENTS` in `scripts/gitops.py`. Removing a name revokes its key at the next `make up`.

**Model.** Clients may send any model name; the gateway replaces it with `LLM_MODEL` and adds the key of the machine, which no agent ever sees. `localhost` in `LLM_BASE_URL` becomes `host.docker.internal`, the Mac with the tunnel. An answer may take 5 minutes. Without `LLM_BASE_URL`, `/v1` is the stub and `make up` prints a warning; the field `model` of every answer tells which one it was. Run `make up` again after changing `.env`.

**Rate limit.** 120 requests per minute for each client. Above that the client gets 429; other clients are not affected.

**Tool rules.** Only `remediation-agent` can see and call `apply_remediation` (policy `action-tools`, ADR 0006). The policy lists the tools that others may use, so a new tool of `action-mcp` must be added there. A refused call gets status 400 and `unknown resource`.

**Agent rules.** Only `alert-bridge` may use `/a2a` (policy `a2a-clients`), all others get 403. Whoever may send a message to an agent can also approve its calls, and agents hold the key `kagent`. The route rewrites the path, so the rest of the controller's API cannot be reached.

**Timeouts.** The gateway waits 10 seconds for an MCP server, and 11 minutes for `action-mcp`, because `verify_slo` waits.

**Masking.** Email addresses, IPv4 addresses, bearer tokens, common API key formats, JWTs and `password=...` pairs become `<EMAIL_ADDRESS>` or `<masked>` before the model sees them. This covers system prompts, messages and tool results.

**Telemetry.** Metrics `agentgateway_*` in Prometheus and traces in Tempo, both with the label `client`. The chart also adds a Grafana dashboard.

## Try it
```bash
kubectl -n agentgateway port-forward svc/gateway 8080 &
KEY=$(kubectl -n agentgateway get secret gateway-clients -o jsonpath='{.data.test}' | base64 -d | jq -r .key)
curl localhost:8080/v1/chat/completions -H "Authorization: Bearer $KEY" \
  -H 'content-type: application/json' -d '{"model":"any","messages":[{"role":"user","content":"hi"}]}'
```

## Limitations
- The stub calls the tool named in the prompt (`CALL <tool> <json>`) or gives a fixed answer. It proves the wiring, not agent quality; no eval result may use it.
- When the tunnel is closed, `/v1` fails and nothing falls back to the stub. Agents then end with an error.
- All IP addresses become the same `<masked>`, so the model cannot tell two of them apart.
- Arguments of tool calls the model made itself are not masked: masking could break their JSON.
- The rate limit is counted in each proxy pod. There is one pod.
- Traffic inside the cluster is plain HTTP.
- `make down PROFILE=agent` leaves the CRDs of the gateway and of Chaos Mesh installed. They use no memory.
