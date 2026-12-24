# Evidence P1-01 LLM endpoint

2026-12-24. A rented machine with an RTX 4090 (24 GB), driver 580.95.05, Ubuntu 22.04 and Docker; `Qwen/Qwen3-8B-AWQ` on vLLM 0.35.0, thinking on. The network round trip from the Mac is 230 ms.

## Tool calls
```
$ make llm-smoke CALLS=10
Qwen/Qwen3-8B-AWQ at http://localhost:8001/v1
chat        ok  2.5 s
tool calls  10/10 valid
```
Through the gateway, with a client key instead of the key of the machine: 10/10 as well.

## Benchmark
`uv run python -m llm.bench`, through the tunnel, 256 tokens per answer:

| Concurrency | Requests | TTFT p50 (ms) | TTFT max (ms) | Tokens/s | Per request |
|---|---|---|---|---|---|
| 1 | 16 | 358 | 371 | 121 | 121 |
| 4 | 16 | 568 | 807 | 392 | 98 |
| 8 | 32 | 870 | 1067 | 621 | 78 |

The time to the first token includes the network. vLLM reports room for 97,280 tokens, or 2.97 requests of the full 32,768.

## Rebuild
| Start | Time |
|---|---|
| Container, image and model deleted; toolkit installed | **2 min 49 s** (limit: 15 min) |
| Image there, model deleted or never downloaded | 76 s |

## What the fake commands had not shown
- The machine had Docker, but no `nvidia-container-toolkit`. The script now installs it.
- The image refused the driver: it asks for CUDA 13.2, and its list of exceptions for driver 580 leaves out GeForce. The script now checks for driver 580 itself and switches the check of the image off. Everything above ran that way.

## Access
- Port 8000 is closed from outside; vLLM listens on 127.0.0.1 only. A request without a key gets 401.
- With the tunnel cut, the gateway answers 503 `connection refused` at once. The loop of `llm/tunnel.md` was back within 8 seconds.
- Not tried: the way without Docker, and the Cloudflare tunnel.
