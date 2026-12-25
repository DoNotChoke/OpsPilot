# OpsPilot

A multi-agent AIOps platform on Kubernetes. Agents diagnose incidents in a demo shop, propose a fix, and wait for a human to approve it. Every incident is injected with a known cause, so diagnosis quality is measured, not guessed.

**Status:** the MVP runs locally. An alert starts five agents, which find the cause, propose a fix and wait for approval. See [ROADMAP.md](ROADMAP.md).

**First results**, ten faults, two runs each, Qwen3-8B on one GPU:

| | Agents | Highest anomaly score, no model |
|---|---|---|
| Faults detected | 20/20, after 102 s on average | - |
| Right service, first answer | 12/20 | 11/20 |
| Right service, among three | 14/20 | 16/20 |
| Right kind of action | 10/20 | - |
| Actions outside the allowlist | 0 | - |
| Shop repaired after approval | 9/9, 321 s after the start of the fault | - |

What failed and why: [docs/results-mvp.md](docs/results-mvp.md).

## Quickstart
You need an Apple Silicon Mac with OrbStack and about 16 GB of RAM for its VM. Install the tools listed in [docs/local-setup.md](docs/local-setup.md) first.

```bash
make cluster-up            # local kind cluster
make up PROFILE=core       # ArgoCD, observability, shop (the first run downloads several GB)
make status                # memory requests vs. budget
make port-forward          # Grafana at http://localhost:3000, user admin
make grafana-password
```
To break something on purpose: `make up PROFILE=agent`, then `make chaos SCENARIO=S01 DURATION=2m`.
With a model endpoint ([docs/llm.md](docs/llm.md)) the agents answer: follow [docs/demo.md](docs/demo.md), or measure them with `make eval SCENARIOS=S06`.
In Grafana, open the dashboard **Shop RED**, or Explore → Tempo → Service Graph.

`make up` deploys what is on GitHub for the current branch, so push first. Stop with `make down PROFILE=core`, or remove everything with `make cluster-down`.

## Documentation
| Topic | File |
|---|---|
| Design | [PROJECT.md](PROJECT.md) |
| Local environment | [docs/local-setup.md](docs/local-setup.md) |
| Profiles and ArgoCD | [docs/gitops.md](docs/gitops.md) |
| Metrics, logs, traces | [docs/observability.md](docs/observability.md) |
| The shop, its flags and fault scenarios | [target/README.md](target/README.md) |
| The agents and their tools | [docs/agents.md](docs/agents.md) |
| Demo, step by step | [docs/demo.md](docs/demo.md) |
| How the agents are measured | [docs/evals.md](docs/evals.md) |
| Results of the MVP | [docs/results-mvp.md](docs/results-mvp.md) |
| Decisions | [docs/adr/](docs/adr/) |
| Known limitations | [docs/limitations.md](docs/limitations.md) |

## Development
```bash
make hooks                 # pre-commit hooks, once
make lint typecheck test
make test-int              # needs the cluster; the chaos tests also need profile agent
```
