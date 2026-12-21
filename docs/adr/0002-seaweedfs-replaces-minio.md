# 0002 — Use SeaweedFS instead of MinIO for S3 object storage

- **Status:** Accepted (chosen by the user on 2026-12-21)
- **Date:** 2026-12-21

## Context
PROJECT.md uses MinIO as local S3 object storage for Iceberg/Lakekeeper, Trino, Feast, MLflow, KFP, truth and postmortems. While pinning versions in P0-02, we found:
- The `minio/minio` repo is archived (last push 2026-04-24).
- There is no official image anymore: `quay.io/minio/minio` returns 401, `docker.io/minio/minio` doesn't exist. The last release is source-only.
- So it's impossible to pin an official MinIO image that has arm64 and still receives security updates.

## Decision
Use **SeaweedFS** (S3 gateway) everywhere PROJECT.md says MinIO.
- Chart `seaweedfs/seaweedfs` **4.59.0** (repo `https://seaweedfs.github.io/seaweedfs/helm`), app **4.59**, image `chrislusf/seaweedfs:4.59` (multi-arch, has `linux/arm64`).
- Locally, use `allInOne` mode (master + volume + filer + S3 in one pod) to save RAM, with `s3.enabled`. Buckets: `landing`, `lake`, `truth`, `mlflow`, `postmortems`.
- Clients talk only via the **S3 API** (endpoint + access key from Secret/env). Don't use SeaweedFS-specific APIs, so that on EKS only the endpoint needs to change to Amazon S3.
- The common name in the docs is "object storage (SeaweedFS S3)". Environment variables follow the S3 convention: `S3_ENDPOINT_URL`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`.

## Consequences
- KFP 2.18.3 already uses SeaweedFS as its default artifact store, so the `ml` profile can share one instance instead of running two storage systems.
- Some MinIO-specific features (console UI, `mc admin`, MinIO-style bucket notifications) are unavailable. Use `aws s3`/`s5cmd`, or the SeaweedFS filer UI.
- SeaweedFS's S3 compatibility lags behind MinIO on a few rarely used APIs (e.g. object lock, some checksum types). Iceberg (S3FileIO), Trino, MLflow and Feast must be verified for real in P2-04/P3; record any issues in `docs/limitations.md`.
- The RAM budget of the `data`/`ml` profiles is unchanged; it must be re-measured at install time in P2-04.

## Alternatives considered
1. **Garage v2.6.0 / RustFS 1.1.0:** lightweight, with arm64. But KFP can't use them out of the box, and their ecosystems are smaller.
2. **MinIO via `cgr.dev/chainguard/minio`:** keeps the design unchanged. But the free tier only has the `latest` tag (must pin by digest), and upstream is discontinued, so there will be no future patches.
3. **Build MinIO from source:** costly to build/maintain multi-arch, and still no patches.
