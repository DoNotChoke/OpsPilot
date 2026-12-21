# Evidence P0-03 — kind cluster + basic Makefile (2026-12-21)

Environment: OrbStack (VM 15.7 GiB, aarch64), kind v0.33.0, kubectl v1.36.1.

## 1. `make cluster-up && kubectl get nodes` → Ready
```text
$ make cluster-up
uv run python scripts/preflight.py
preflight: OK
Creating cluster "opspilot" ...
 • Ready after 17s 💚
Set kubectl context to "kind-opspilot"
node/opspilot-control-plane condition met          # first run 1m48s total (pulling node image)

$ kubectl get nodes -o wide
NAME                     STATUS   ROLES           VERSION   OS-IMAGE                       KERNEL-VERSION                          CONTAINER-RUNTIME
opspilot-control-plane   Ready    control-plane   v1.37.0   Debian GNU/Linux 13 (trixie)   7.2.12-orbstack-00394-gbecdd6130068 (arm64)   containerd://2.3.4
```

**Idempotent and reproducible:**
```text
$ make cluster-up            # 2nd run
cluster opspilot already exists, only exporting kubeconfig
node/opspilot-control-plane condition met
$ make cluster-down          # 0.26s, deletes only opspilot
Deleted nodes: ["opspilot-control-plane"]
$ make cluster-up            # rebuild: 24.6s
node/opspilot-control-plane condition met
```

**Preflight with docker stopped:**
```text
$ DOCKER_HOST=unix:///nonexistent.sock uv run python scripts/preflight.py
preflight: docker daemon is not running (start OrbStack first)      # exit 1
```

## 2. `make status`
```text
$ make status
Profile: core (budget 6.0 GiB)

NAMESPACE                 PODS      REQUESTS
kube-system                  8        290 Mi
local-path-storage           1          0 Mi
--------------------------------------------
TOTAL                        9      0.28 GiB / 6.0 GiB (5%) OK          # exit 0
```

Over budget (temporary profile file, 0.1 GiB) and an invalid profile:
```text
TOTAL                        9      0.28 GiB / 0.1 GiB (283%) OVER BUDGET   # exit 2
$ make status PROFILE=foo
unknown profile: foo (available: core, agent, data, ml)                       # exit 1
```

## 3. Test
`make lint typecheck test` → 43 passed. Includes:
- `tests/test_status.py`: quantity parser (parametrize + 2 hypothesis property tests), init/sidecar/overhead, skipping finished pods, budget matches CLAUDE.md, exit codes 0/1/2.
- `tests/test_preflight.py`: missing tool, enough RAM, insufficient RAM.

## Notes
- `kube-apiserver`, `kube-controller-manager`, `kube-scheduler`, `kube-proxy` and `local-path-provisioner` declare no memory request. So the 290 Mi of `kube-system` is lower than the RAM the control plane actually uses (about 0.6–0.8 GiB). `make status` measures requests, matching the budget definition; see actual RAM with `docker stats` / `orb`.
