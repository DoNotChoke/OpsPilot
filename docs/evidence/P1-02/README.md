# Evidence P1-02 agentgateway

In progress: the gateway works with a stub model (T17, 2026-12-22). P1-02 closes when `/v1` reaches the real model (T27).

## Acceptance
| Check | Result |
|---|---|
| `/v1/chat/completions` with a key | 200, answer from the stub |
| No key or a wrong key, on `/v1`, `/mcp` and `/a2a` | 401 |
| 150 requests in a row from one client | 429 after the limit; another client still gets 200 |
| IP, email and API key in a system prompt, a user message and a tool result | The stub receives none of them; the pod name next to them stays |
| `agentgateway_requests_total` in Prometheus | Counted per client and status |
| Trace in Tempo | Service `gateway`, with client, status and token counts |

```
$ uv run pytest tests/integration/test_gateway.py -m integration
9 passed in 8.09s
```

Requests per client and status after the tests:
```
alert-bridge 200 2
test 200 236
test 429 71
test 503 4
unknown 401 13
```

## Prompts and keys stay private
- Gateway logs and the inspected trace contain no prompt text, only token counts and the client name.
- After the Secret `gateway-clients` was deleted, `make up` made new keys. The old key gets 401 and the new one 200, without a restart. Running `make up` again changes nothing.

## Resources and GitOps
- The gateway requests 216 Mi: controller 128, proxy 64, stub 24. Profile `agent` so far: 4.69 GiB of 11 GiB.
- `make down PROFILE=agent` takes 38 s, `make up PROFILE=agent` afterwards 26 s with cached images. All 15 applications are Synced/Healthy.
