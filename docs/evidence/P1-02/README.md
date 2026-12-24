# Evidence P1-02 agentgateway

The gateway with a stub model (T17, 2026-12-22), then with the real one (T27, 2026-12-24).

## The real model
`/v1/chat/completions` through the gateway, `tests/integration/test_model.py`:
- The answer says `"model": "Qwen/Qwen3-8B-AWQ"`, although the client asked for `default`, and holds a valid tool call. `make llm-smoke CALLS=10` through the gateway: 10/10.
- Tokens per client and model are in Prometheus, for example 69,145 in and 19,509 out for `kagent` after the questions in P1-03.
- The trace has two spans, `POST /v1/*` and `POST host.docker.internal:8001`.

The checks below use the stub, now at `/stub/v1`, with the same keys, limit and masking policy. All 10 tests passed again.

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

## All tests after the move to the real model (2026-12-24)
Integration: gateway 10, model 2, kagent 64, shop, rag and observability 29, chaos 11, action 13, opsdata 24. Two real problems showed up on the way:
- `payment` went on failing for minutes after its flag was off, because it had missed the change (`target/README.md`). Fixed; no stream of `payment`, `ad` or `recommendation` ended in the 14 minutes after that.
- Two tests of `opsdata-mcp` depended on luck: one took a change of an earlier test for its own, one judged `payment` by the slowest of about 15 calls.

Do not run the gateway and kagent tests at the same time: both use the stub, and one of them reads its last request.

## Prompts and keys stay private
- Gateway logs and the inspected trace contain no prompt text, only token counts and the client name.
- After the Secret `gateway-clients` was deleted, `make up` made new keys. The old key gets 401 and the new one 200, without a restart. Running `make up` again changes nothing.

## Resources and GitOps
- The gateway requests 216 Mi: controller 128, proxy 64, stub 24. Profile `agent` so far: 4.69 GiB of 11 GiB.
- `make down PROFILE=agent` takes 38 s, `make up PROFILE=agent` afterwards 26 s with cached images. All 15 applications are Synced/Healthy.
