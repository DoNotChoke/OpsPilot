# Known limitations

> Honestly record what doesn't work, or works differently, in the local environment (kind, arm64, 24 GB), with a workaround.
> Each row states the task that discovered the limitation.

| # | Limitation | Scope | Workaround / plan | Task |
|---|---|---|---|---|
| L1 | No GitHub remote yet, so the CI workflow has only been checked with `actionlint`, not run for real | CI | Run for real once the user creates the repo | P0-01 |
| L2 | Community MinIO is discontinued: upstream repo archived (last push 2026-04-24), no official image anymore (`quay.io/minio/minio` returns 401, `docker.io/minio/minio` doesn't exist). The last release, RELEASE.2025-10-15T17-29-55Z, is source-only | Object storage for the `data`/`ml` profiles (Lakekeeper, Trino, Feast, MLflow, KFP) | **Awaiting the user's choice** (an architecture change from PROJECT.md). Proposed: (1) SeaweedFS 4.59 (`ghcr.io/chrislusf/seaweedfs`, arm64, already the KFP 2.18.3 default); (2) Garage v2.6.0 (`dxflrs/garage`, arm64) or RustFS 1.1.0 (arm64); (3) keep MinIO via `cgr.dev/chainguard/minio` (arm64, but the free tier only has the `latest` tag, so it must be pinned by digest). Once chosen, write an ADR and update PROJECT.md | P0-02 |
