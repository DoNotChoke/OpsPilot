# The model (vLLM, Qwen3-8B)

The model runs on a rented GPU machine, outside the cluster. Until that machine is there, the gateway answers with a stub (`tests/stub_llm/`). What is here so far was tested against the stub and with fake commands; the first run on a real GPU is T27.

| File | What it does |
|---|---|
| `llm/setup.sh` | Installs and starts vLLM on the rented machine |
| `llm/tunnel.md` | How this Mac and the cluster reach it |
| `llm/smoke.py` | `make llm-smoke`: is the endpoint usable for agents? |
| `llm/bench.py` | How fast is it? |

## Set up the machine
It needs Linux, an NVIDIA GPU with at least 16 GB, and about 40 GB of disk.

```bash
openssl rand -hex 32                                    # the key; put it into .env as LLM_API_KEY
scp llm/setup.sh <user>@<machine>:
ssh -t <user>@<machine> 'read -rsp "key: " LLM_API_KEY; export LLM_API_KEY; bash setup.sh'
```

Then open the tunnel (`llm/tunnel.md`), copy `.env.example` to `.env`, fill it in and run `make llm-smoke CALLS=10`.

The script can be run again at any time and replaces the running server. It stops with a reason if the GPU is missing or too small, if vLLM ends, if it is not ready after 15 minutes, or if a request without a key is let in.

| Variable | Default | |
|---|---|---|
| `LLM_API_KEY` | required | At least 32 characters |
| `LLM_MODEL` | `Qwen/Qwen3-8B-AWQ` | Pinned revision. Another model uses `main` unless `LLM_REVISION` is set |
| `LLM_CONTEXT` | `32768` | Tokens per request, what the model was trained for |
| `LLM_THINKING` | `true` | `false` gives faster answers with less reasoning. To be compared when the agents exist (T28) |
| `LLM_PORT` | `8000` | On the machine itself |

Settings that matter for agents: `--tool-call-parser hermes`, the format in which Qwen3 writes tool calls, and `--reasoning-parser qwen3`, which keeps its thoughts out of the answer.

## make llm-smoke
Asks for one chat answer and `CALLS` tool calls (default 1; the acceptance of P1-01 is 10 of 10). The model is free not to call the tool, as it is for the agents. Forcing the call would make vLLM guarantee valid JSON and prove nothing.

A call must have the right name, arguments that are JSON and fit the schema, and the values that were asked for. The reason of a failure is printed. Without `LLM_BASE_URL` the check is skipped with a message; an endpoint that is set but does not answer is a failure.

## Benchmark
```bash
uv run python -m llm.bench
```
Streams answers of 256 tokens with 1, 4 and 8 requests at a time, 64 in total, and prints a table: time to the first token, tokens per second for the whole server and per request. Every prompt starts with a random id, since vLLM would otherwise answer from its cache. With a model that thinks, the first token is the first thought.

Run it through the tunnel, not through the gateway, whose rate limit is 120 requests per minute.
