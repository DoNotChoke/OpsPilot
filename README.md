# OpsPilot

A multi-agent AIOps platform on Kubernetes. Agents diagnose incidents in a demo shop, propose a fix, and wait for a human to approve it. Every incident is injected with a known cause, so diagnosis quality is measured, not guessed.

**Status:** Phase 0 is done: the cluster, GitOps, observability and the target shop run locally. Agents come in Phase 1. See [ROADMAP.md](ROADMAP.md).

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
| Decisions | [docs/adr/](docs/adr/) |
| Known limitations | [docs/limitations.md](docs/limitations.md) |

## Development
```bash
make hooks                 # pre-commit hooks, once
make lint typecheck test
make test-int              # needs the cluster; the chaos tests also need profile agent
```
