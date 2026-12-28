# Local environment setup

## 1. Container runtime: OrbStack
```bash
brew install --cask orbstack
open -a OrbStack                  # first time: finish onboarding in the UI
orb config set memory_mib 16384   # give the VM up to 16 GiB
orb stop && orb start             # apply the config
docker context use orbstack
docker info --format '{{.MemTotal}} {{.Architecture}}'   # ≈ 15.7 GiB, aarch64
```
OrbStack only uses RAM when needed; 16 GiB is a ceiling, not reserved upfront. If Docker Desktop is still installed, quit it to avoid running two VMs.

## 2. Tool
```bash
brew install kind kubectl helm gitleaks actionlint shellcheck argocd prometheus   # prometheus: for promtool
brew install openjdk@21   # for the Spark tests, which find it without further settings
uv python install 3.12 && uv sync && make hooks
```
- **kubectl version skew:** OrbStack links its own kubectl (v1.33.9) into `/usr/local/bin`, which comes before Homebrew's on the default PATH. That is four minor versions behind the v1.37 cluster (outside the ±1 support window). Check with `which -a kubectl`; put `/opt/homebrew/bin` first in PATH to use the Homebrew v1.37 client.

## 3. Cluster
```bash
make cluster-up     # preflight → kind create (if missing) → wait for node Ready
make status         # requests.memory per namespace vs budget (enabled profile by default)
make cluster-down   # deletes only the opspilot cluster
```

- **Preflight** (`scripts/preflight.py`) stops if: `docker`, `kind`, `kubectl` or `helm` is missing; the docker daemon is not running; the VM has less than 14 GiB.
- **Config** (`infra/kind/cluster.yaml`): 1 control-plane, node image pin digest (kind v0.33.0 → Kubernetes v1.37.0), ports 80/443 mapped to the host, label `ingress-ready=true`.
- `cluster-up` is **idempotent**: if the cluster already exists, it only re-exports kubeconfig and waits for Ready.
- The first run takes about 2 minutes (pulling the node image); rebuilding with a warm cache takes about 25 seconds.

## 4. RAM budget — `make status`
- Budgets live in `infra/profiles.toml`: core 6, agent 11, data 12, ml 10 GiB.
- `make status` sums the **effective** requests.memory of every running pod, including `kube-system`:
  - add app containers and sidecar init containers;
  - take the max with each init container;
  - add `spec.overhead`.
- Exit codes: `0` within budget, `2` over budget, `1` error (invalid profile, kubectl failure).
- The script always calls `kubectl --context kind-opspilot`, so it never reads another cluster by mistake, whatever the current-context is.
- Containers without requests (outside `kube-system` and `local-path-storage`) are listed in the warning section.
- The budget is that of the enabled profile, read from the ArgoCD root Applications (`opspilot.io/root=true`, label `opspilot.io/profile`); with several, the largest budget wins; with none, `core`. `PROFILE=` overrides it. See `docs/gitops.md`.

## 5. What if there are other kind clusters?
- OpsPilot targets always specify `--name opspilot` or `--context kind-opspilot`, so they never touch other clusters.
- Other clusters still consume RAM in the same VM, and `make status` does **not** see that RAM. Stop or delete other clusters while working on OpsPilot.
- Check with `kind get clusters`.

## 6. Notes for later tasks
- **Chaos Mesh (P1-08):** the node uses containerd 2.x with the socket `/run/containerd/containerd.sock` inside the node, so no `extraMounts` are needed. Helm values: `chaosDaemon.runtime=containerd`, `chaosDaemon.socketPath=/run/containerd/containerd.sock`.
- **Host ports 80/443:** if another process is holding them, `kind create` will fail. Check with `lsof -nP -iTCP:80 -sTCP:LISTEN`.
