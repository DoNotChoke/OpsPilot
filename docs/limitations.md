# Known limitations

> Honestly record what doesn't work, or works differently, in the local environment (kind, arm64, 24 GB), with a workaround.
> Each row states the task that discovered the limitation.

| # | Limitation | Scope | Workaround / plan | Task |
|---|---|---|---|---|
| L1 | No GitHub remote yet, so the CI workflow has only been checked with `actionlint`, not run for real | CI | **Resolved (2026-12-21):** repo `github.com/DoNotChoke/OpsPilot` created; CI runs green on it. | P0-01 |
| L3 | ArgoCD deploys from GitHub, so `make up` needs network access and a pushed branch; uncommitted or unpushed changes are never deployed | Local GitOps | Commit and push first (`ALLOW_UNPUSHED=1` deploys whatever origin has). Already-synced workloads keep running offline. See ADR 0003 | P0-04 |
| L4 | Chaos Mesh creates a `PodNetworkChaos` object in `shop` for each pod hit by a network fault and keeps it afterwards. It names the affected pod | Agents could read the answer | Agent roles get no access to `chaos-mesh.org`, tested in P1-03. The matching events are already blocked by the policy `hide-chaos-events` | P1-08 |
| L5 | kagent 0.10.7 does not pass a rejection from a parent agent to its child. The tool does not run, but the child's task stays paused, and approving it later runs the tool | Approvals through the commander, also in the kagent UI | Our approver rejects at the child as well (`tests/integration/a2a.py`, tested). `action-mcp` must give proposals a short lifetime, so that a late approval fails (P1-05) | P1-03 |
| L6 | The kagent controller does not authenticate callers (`auth.mode: unsecure`): anything in the cluster that reaches port 8083 can start tasks and approve calls | Local cluster | Not exposed outside the cluster. Restrict access before the first agent that can change something (P1-07) | P1-03 |
| L2 | Community MinIO is discontinued: upstream repo archived (last push 2026-04-24), no official image anymore (`quay.io/minio/minio` returns 401, `docker.io/minio/minio` doesn't exist). The last release, RELEASE.2025-10-15T17-29-55Z, is source-only | Object storage for the `data`/`ml` profiles (Lakekeeper, Trino, Feast, MLflow, KFP) | **Resolved (2026-12-21): using SeaweedFS 4.59, see ADR 0002.** Alternatives considered: Proposed: (1) SeaweedFS 4.59 (`ghcr.io/chrislusf/seaweedfs`, arm64, already the KFP 2.18.3 default); (2) Garage v2.6.0 (`dxflrs/garage`, arm64) or RustFS 1.1.0 (arm64); (3) keep MinIO via `cgr.dev/chainguard/minio` (arm64, but the free tier only has the `latest` tag, so it must be pinned by digest). | P0-02 |
