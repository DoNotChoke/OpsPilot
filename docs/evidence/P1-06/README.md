# Evidence P1-06 rag-mcp

Measured on kind on 2026-12-24 with 12 runbooks (60 pieces).

## recall@3 = 0.95 (required: 0.80)
`uv run pytest -s -m integration tests/integration/test_rag.py`, against the running server. The questions were committed in `6bf7ffd`, before the search was written.

```
   1  bad image tag -> bad-deploy, faulty-feature-flag, crash-loop
   1  new pod stays in ImagePullBackOff while the old one still serves -> bad-deploy, dependency-down, kafka-lag
   1  problems started right after a new version was released -> bad-deploy, high-error-rate, crash-loop
   1  container restarts again and again with exit code 1 -> crash-loop, out-of-memory, dependency-down
   1  pod is in back-off after repeated failures to start -> crash-loop, dependency-down, bad-deploy
   1  OOMKilled -> out-of-memory, dependency-down, bad-deploy
   1  memory usage close to its limit, process gets killed -> out-of-memory, crash-loop, cache-failure
   1  callers wait one second but the service itself answers in 3 ms -> network-latency, slow-service, cpu-saturation
   1  client p99 is much higher than server p99 -> network-latency, slow-service, cpu-saturation
   1  the service itself has become slow, no errors -> slow-service, high-error-rate, network-latency
miss  half of the requests fail but pods are healthy -> dependency-down, bad-deploy, crash-loop
   1  error ratio jumped to 50 percent and logs show an exception -> high-error-rate, crash-loop, cache-failure
   2  a feature flag was switched on just before the errors -> high-error-rate, faulty-feature-flag, cpu-saturation
   1  CPU usage at 100 percent of the limit, throttling -> cpu-saturation, slow-service, out-of-memory
   1  requests to a downstream service time out, it receives no traffic at all -> dependency-down, high-error-rate, slow-service
   1  connection refused when calling another service -> dependency-down, high-error-rate, dns-failure
   1  no such host, name resolution fails -> dns-failure, dependency-down, high-error-rate
   1  every request goes to the database because nothing is found in Redis -> cache-failure, bad-deploy, high-error-rate
   1  consumer group is falling behind, messages pile up -> kafka-lag, cache-failure, dependency-down
   2  orders are processed minutes late although the topic receives them in time -> slow-service, kafka-lag, faulty-feature-flag
recall@3 0.95, recall@1 0.85, 19 ms each
```

## Ways to search
The same questions in a temporary schema of the same database:

| | Right one first | In the top 3 |
|---|---|---|
| Words only | 16 | 17 |
| Meaning only | 16 | 20 |
| Both, joined by rank | 16 | 19 |
| Both, with rerank (used) | 17 | 19 |

With 20 questions, a difference of one says little. The hybrid stays as planned, because exact terms such as error names count more with longer texts.

## Scores of questions that fit and that do not

| Question | Best match | Score |
|---|---|---|
| bad image tag | `bad-deploy` | 0.79 |
| how do I bake bread | `cache-failure` | 0.37 |
| who won the football match | `high-error-rate` | 0.33 |

With three made-up incidents, matching descriptions scored 0.48 to 0.64 and unrelated ones up to 0.32.

## Ingestion can be repeated
After a restart of the server:
```
{"logger": "services.rag_mcp.ingest", "message": "runbooks indexed", "total": 12, "changed": 0}
```
`documents` still has 12 rows and `pieces` 60. The integration test also lets three servers ingest at the same time, changes one runbook and removes others.

## Speed and memory
20 calls per client through a port-forward:

| | p50 | p95 |
|---|---|---|
| Short question, 1 client | 21 ms | 108 ms |
| Short question, 8 clients | 57 ms | 75 ms |
| 2000 characters, 8 clients | 344 ms | 484 ms |

The peak was 379 MB with a limit of 512 MiB. Profile `agent` requests 6.15 of 11 GiB.

## Tests
468 unit tests. 138 integration tests on kind: rag 13, action 13, chaos 11, gateway and kagent 62, opsdata 24, shop and observability 15.

`test_s08_saturates_the_cpu_limit_of_ad` failed in the full run and passed after the pod of `ad` was replaced; see limitation L10. It has nothing to do with `rag-mcp`.
