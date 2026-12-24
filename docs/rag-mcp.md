# rag-mcp

MCP tools that search what is already known: runbooks and closed incidents. Part of profile `agent`, namespace `opspilot`. Agents reach it at `http://gateway.agentgateway:8080/mcp/rag`, with their gateway key.

| Tool | Answers | Source |
|---|---|---|
| `search_runbook(query, k=3)` | How do I recognise, check, fix and verify this kind of fault? | `docs/runbooks/` |
| `similar_incidents(description, k=3)` | Did something like this happen before, what was the cause, and what was done? | Closed incidents; none are recorded yet |

Both return the best match first with a `score` from 0 to 1. The fields are explained in `contracts/runbook_search.schema.json` and `contracts/similar_incidents.schema.json`. A runbook comes with its whole text, because it is short (under 250 words).

## How a search works
1. **By meaning.** A small model (`BAAI/bge-small-en-v1.5`) turns the question into 384 numbers. Texts with a similar meaning have similar numbers, and pgvector compares them.
2. **By words.** Postgres full text search finds pieces that share words with the question. This helps with exact terms such as `OOMKilled`.
3. **Join.** Reciprocal rank fusion adds `1 / (60 + rank)` from both rankings and keeps the best 10 pieces.
4. **Rerank.** `score = 0.7 × closeness of meaning + 0.3 × share of the question's words that were found`. The best piece stands for its document.

There is always a best match, even for nonsense. In a small trial, unrelated questions stayed below 0.4 and matching ones were at 0.48 or higher. The tool descriptions tell the model so; the server does not cut anything off.

## The index
- The image contains the model and the runbooks (`services/rag_mcp/assets.py`, pinned revision, checked by SHA-256). The server needs no internet.
- Runbooks are cut at their headings, longer sections at 200 words. Each piece starts with the title and the heading.
- At its start the server compares a hash of each runbook with the index. It embeds only new and changed ones and deletes removed ones, so starting again adds no duplicates. If Postgres is not there yet, it tries every 10 seconds; until then `search_runbook` returns an error.
- Tables `documents` and `pieces` in the database `rag_mcp`, created by the server.

## Add or change a runbook
Write `docs/runbooks/<name>.md` with the sections Symptoms, Check, Fix and Verify, then `make build SVC=rag-mcp`. Describe the kind of fault. Scenario ids, services and flags of the shop do not belong there, since the evals would then measure whether an agent can read the answer; `tests/test_rag_documents.py` checks this.

`evals/rag_questions.yaml` holds 20 questions with the expected runbook. `make test-int` measures recall@3 and fails below 0.8. Do not change questions to improve the result.

## Run and configure
```bash
make build SVC=rag-mcp        # after a change of code or runbooks: build, load, restart
kubectl -n opspilot logs deploy/rag-mcp | grep indexed
```

| Variable | Default |
|---|---|
| `RAG_DATABASE_URL` | Required. From the Secret `rag-mcp-database`, created by `make up` |
| `RAG_ASSETS_DIR` | `assets`: the folders `model` and `runbooks` |
| `RAG_PORT`, `RAG_LOG_LEVEL` | `8000`, `INFO` |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | Not set: no traces. The chart sets the collector |

The pod has no Kubernetes permissions. Metrics and log lines are the same as in `docs/opsdata-mcp.md`.

## Limitations
- No incidents are recorded yet, so `similar_incidents` returns an empty list. Phase 4 indexes the postmortems (`rag_index`). They must come from the agents' own work, never from `truth`.
- The questions and the runbooks have the same author, so the recall is probably better than with real questions. With 20 questions, one more or less is 5 points.
- Search by meaning alone found 20 of 20 in the top 3, the hybrid 19. The difference is one question; the weights were not tuned to it.
- Every piece is compared with the question, without a vector index. That is exact, and enough for thousands of pieces.
- The model understands English only and reads about 350 words of a question; the rest is ignored.
- The image has 695 MB, more than twice that of the other services, because of the model and its runtime. Building it needs access to huggingface.co.
- The server itself does not check keys; the gateway does. Acceptable for read-only data.
