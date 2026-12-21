# Evidence P0-02 — Version pinning (2026-12-21)

## Summary
- `versions.md` has all 24 rows: chart version, app version, source URL, arm64 and notes. There is also a "Notes for later tasks" section (a–d).
- `make check-arm64` checks **87 images**: 85 `yes`, 0 `no`, 2 `unknown`. Both `unknown` rows are official MinIO images, which no longer exist.
- 23/24 components have arm64 for every main image. The only row that is not `yes` is **MinIO** (upstream archived, no official image anymore); it is recorded in `docs/limitations.md` L2 and awaits the user's choice of replacement.
- vLLM runs on a rented GPU machine (amd64), so arm64 is not required. The `vllm/vllm-openai:v0.35.0` image still has arm64.

## How versions were looked up
- Latest release (skipping pre-releases): the `https://github.com/<repo>/releases/latest` redirect.
- Charts: `helm search repo <repo>/<chart> --versions` and `helm show chart` (OCI charts: `helm show chart oci://...`). The Flink operator is the exception: read from Apache's release directory (`downloads.apache.org/flink/`).
- Default images: offline `helm template` of each pinned chart (no cluster access), then filter `image:` lines. For ArgoCD and KFP, read the manifests of the pinned tag.
- kind: v0.33.0 release notes list the default image `kindest/node:v1.37.0@sha256:a1ed56cf…580ae5`; the digest matches `docker buildx imagetools inspect`. Docker Hub `kindest/node` has no v1.38 yet.
- kagent CRDs: `helm pull` of chart `kagent-crds` 1.1.0. All 8 CRDs belong to group `api.kagent.dev`, with only version `v1alpha3` (served + storage).

## `make check-arm64` output (abridged)
Grouped by component:

| Component | Images | yes | no | unknown |
|---|---|---|---|---|
| kind | 1 | 1 | 0 | 0 |
| argocd | 2 | 2 | 0 | 0 |
| kube-prometheus-stack | 8 | 8 | 0 | 0 |
| loki | 3 | 3 | 0 | 0 |
| tempo | 1 | 1 | 0 | 0 |
| grafana | 1 | 1 | 0 | 0 |
| otel-collector | 1 | 1 | 0 | 0 |
| otel-demo | 24 | 24 | 0 | 0 |
| kagent | 4 | 4 | 0 | 0 |
| agentgateway | 2 | 2 | 0 | 0 |
| chaos-mesh | 4 | 4 | 0 | 0 |
| strimzi | 1 | 1 | 0 | 0 |
| flink-operator | 3 | 3 | 0 | 0 |
| spark-operator | 1 | 1 | 0 | 0 |
| airflow | 5 | 5 | 0 | 0 |
| trino | 1 | 1 | 0 | 0 |
| lakekeeper | 1 | 1 | 0 | 0 |
| minio | 3 | 1 | 0 | 2 |
| minio-alt | 3 | 3 | 0 | 0 |
| feast | 1 | 1 | 0 | 0 |
| kfp | 9 | 9 | 0 | 0 |
| mlflow | 2 | 2 | 0 | 0 |
| kserve | 5 | 5 | 0 | 0 |
| vllm | 1 | 1 | 0 | 0 |

A few representative rows, including every row that is not `yes`:
```text
| kind | `kindest/node:v1.37.0` | linux/amd64, linux/arm64 | yes |
| argocd | `quay.io/argoproj/argocd:v3.6.7` | linux/amd64, linux/arm64, linux/s390x, linux/ppc64le | yes |
| kagent | `ghcr.io/kagent-dev/kagent/controller:1.1.0` | linux/amd64, linux/arm64 | yes |
| kagent | `ghcr.io/kagent-dev/kagent/golang-adk:1.1.0` | linux/amd64, linux/arm64 | yes |
| agentgateway | `cr.agentgateway.dev/agentgateway:v1.8.1` | linux/amd64, linux/arm64 | yes |
| chaos-mesh | `cr.chaos-mesh.dev/chaos-mesh/chaos-mesh:v2.8.10` | linux/amd64, linux/arm64 | yes |
| kserve | `kserve/lgbserver:v0.21.0` | linux/amd64, linux/arm64 | yes |
| vllm | `vllm/vllm-openai:v0.35.0` | linux/arm64, linux/amd64 | yes |
| minio | `quay.io/minio/minio:RELEASE.2025-09-07T16-13-09Z` | error: ERROR: unexpected status from HEAD request to https://quay.io/v2/minio/minio/manifests/RELEASE.2025-09-07T16-13-09Z: 401 Unauthorized | unknown |
| minio | `docker.io/minio/minio:latest` | error: ERROR: pull access denied, repository does not exist or may require authorization: server message: insufficient_scope: authorization failed | unknown |
| minio | `cgr.dev/chainguard/minio:latest` | linux/amd64, linux/arm64 | yes |
| minio-alt | `ghcr.io/chrislusf/seaweedfs:4.59` | linux/amd64, linux/s390x, linux/ppc64le, linux/arm/v7, linux/386, linux/arm64 | yes |
| minio-alt | `dxflrs/garage:v2.6.0` | linux/arm64, linux/amd64, linux/386, linux/arm | yes |
| minio-alt | `rustfs/rustfs:1.1.0` | linux/amd64, linux/arm64 | yes |

Total 87 images: yes 85, no 0, unknown 2
```

Rerun: `make check-arm64`. The command only reads registries; the image list lives in `scripts/arm64-images.txt`.

## Quality checks
```text
$ make lint typecheck test
uv run ruff format --check .
16 files already formatted
uv run ruff check .
All checks passed!
uv run mypy .
Success: no issues found in 4 source files
uv run pytest
tests/scripts/test_check_arm64.py .................   (17 new tests, no network calls)
tests/test_repo_contract.py .................
tests/test_secret_scan.py ..
36 passed in 0.99s
```

## Findings for the user to review
1. **MinIO is discontinued** (L2). Need to choose between SeaweedFS, Garage/RustFS or Chainguard MinIO, then write an ADR.
2. **kagent 1.1.0 changed its API:** CRD `api.kagent.dev/v1alpha3`, and it needs an external Postgres.
3. **Grafana/Loki/Tempo charts moved to `grafana-community`.** The corresponding charts in the `grafana` repo are deprecated, and `grafana/loki` is now the GEL chart.
4. **Airflow:** pinned app 3.2.2 (the default of chart 1.22.0) instead of 3.4.1. **MLflow:** the community chart is still at 3.16.0, while the latest release is 3.19.0.
