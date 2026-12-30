# Pinned versions

> Filled in at **P0-02** (2026-12-21): the latest stable release at pin time. Do not bump versions midway without an ADR (PROJECT §10).
> arm64 column: `yes` / `no` / `unknown`. Any row that isn't `yes` must have a remediation path and be added to `docs/limitations.md`.
> The arm64 column comes from `make check-arm64` (image list in `scripts/arm64-images.txt`, output in `docs/evidence/P0-02/`). A row is `yes` when **every** main image of that component has `linux/arm64`.

| Component | Chart version | App version | Source | arm64 | Notes |
|---|---|---|---|---|---|
| kind | — | v0.33.0 | [kind v0.33.0](https://github.com/kubernetes-sigs/kind/releases/tag/v0.33.0) | yes | Released 2026-08-26, still the latest as of 2026-12-21. `darwin/arm64` binary installed. |
| Kubernetes (node image) | — | v1.37.0 — `kindest/node:v1.37.0@sha256:a1ed56cfb0e7b93589bdf97c8cd566405a265939e3620fc4f5de89adff580ae5` | [kind v0.33.0 release notes](https://github.com/kubernetes-sigs/kind/releases/tag/v0.33.0) | yes | Default image of kind 0.33.0; digest matches `imagetools inspect`. Upstream already has K8s v1.38.0, but kind hasn't released a 1.38 node image (Docker Hub `kindest/node` only goes up to v1.37.0), so 1.37.0 is pinned. |
| ArgoCD | — (uses the `core-install.yaml` manifest); chart `argo/argo-cd` 10.20.12 if Helm is needed | v3.6.7 | [argo-cd v3.6.7](https://github.com/argoproj/argo-cd/releases/tag/v3.6.7), [core-install.yaml](https://raw.githubusercontent.com/argoproj/argo-cd/v3.6.7/manifests/core-install.yaml) | yes | `core-install.yaml` is available for v3.6.7 (image `quay.io/argoproj/argocd:v3.6.7` + `redis:8.10.1-alpine`). Helm chart 10.20.12 is still on app v3.6.6, so P0-04 uses the core manifest. |
| kube-prometheus-stack | 96.9.1 | prometheus-operator v0.96.0; Prometheus v3.17.0; Alertmanager v0.35.1 | [kube-prometheus-stack-96.9.1](https://github.com/prometheus-community/helm-charts/releases/tag/kube-prometheus-stack-96.9.1), [Prometheus v3.17.0](https://github.com/prometheus/prometheus/releases/tag/v3.17.0) | yes | Repo `https://prometheus-community.github.io/helm-charts`. Subcharts: grafana 15.5.0 (grafana-community, OCI), kube-state-metrics 9.2.0, node-exporter 6.0.1. Has an OTLP receiver and a remote-write receiver (see note a). |
| Loki | 22.6.0 (`grafana-community/loki`) | 3.7.11 | [loki-22.6.0](https://github.com/grafana-community/helm-charts/releases/tag/loki-22.6.0), [Loki v3.7.11](https://github.com/grafana/loki/releases/tag/v3.7.11) | yes | Repo `https://grafana-community.github.io/helm-charts`. The `grafana/loki` chart in the `grafana` repo is now the Grafana Enterprise Logs chart (7.7.0, app 3.6.20); not used. Single-binary: `deploymentMode=SingleBinary`, filesystem storage. |
| Tempo | 3.2.2 (`grafana-community/tempo`) | 3.1.2 | [tempo-3.2.2](https://github.com/grafana-community/helm-charts/releases/tag/tempo-3.2.2), [Tempo v3.1.2](https://github.com/grafana/tempo/releases/tag/v3.1.2) | yes | Monolithic ("Single Binary Mode") chart, actively maintained. `grafana/tempo` is deprecated (last release 1.24.4, app 2.9.0). See note b. |
| Grafana | 15.5.0 (`grafana-community/grafana`) | 13.4.0 | [grafana-15.5.0](https://github.com/grafana-community/helm-charts/releases/tag/grafana-15.5.0), [Grafana v13.4.0](https://github.com/grafana/grafana/releases/tag/v13.4.0) | yes | `grafana/grafana` is deprecated (10.5.15, app 12.3.1). kube-prometheus-stack 96.9.1 already pulls in the matching 15.5.0 subchart, so no separate Grafana install is needed. |
| OTel Collector | 0.185.0 (`open-telemetry/opentelemetry-collector`) | 0.167.0 (`otel/opentelemetry-collector-contrib`) | [chart 0.185.0](https://github.com/open-telemetry/opentelemetry-helm-charts/releases/tag/opentelemetry-collector-0.185.0), [collector v0.167.0](https://github.com/open-telemetry/opentelemetry-collector-releases/releases/tag/v0.167.0) | yes | The chart requires setting `mode` and `image.repository`; use the contrib distribution. Logs go to Loki via OTLP (`otlphttp`); metrics go to Prometheus via the OTLP receiver or remote write. |
| OTel Demo | 0.43.1 (`open-telemetry/opentelemetry-demo`) | 3.2.0 | [chart 0.43.1](https://github.com/open-telemetry/opentelemetry-helm-charts/releases/tag/opentelemetry-demo-0.43.1), [demo 3.2.0](https://github.com/open-telemetry/opentelemetry-demo/releases/tag/3.2.0) | yes | All `ghcr.io/open-telemetry/demo:3.2.0-*` images have arm64. flagd `v0.19.0`. Minimal-mode values in note c. |
| kagent (chart + CRD apiVersion) | 0.10.7 (`oci://ghcr.io/kagent-dev/kagent/helm/kagent` + `.../helm/kagent-crds`) | 0.10.7; CRD `kagent.dev/v1alpha2` | [kagent v0.10.7](https://github.com/kagent-dev/kagent/releases/tag/v0.10.7) | yes | Not the latest line on purpose: 1.x requires Agent Substrate (ADR 0004). `v1alpha1` is still served but not used. CRDs: Agent, SandboxAgent, ModelConfig, RemoteMCPServer and others. The bundled Postgres can be replaced through `database.postgres.url`. Subchart kagent-tools 0.3.2. Agent runtimes: `golang-adk:0.10.7` (default) and `app:0.10.7` (Python). |
| agentgateway | 1.8.1 (`oci://cr.agentgateway.dev/charts/agentgateway` + `agentgateway-crds`) | v1.8.1; CRD `agentgateway.dev/v1alpha1` | [agentgateway v1.8.1](https://github.com/agentgateway/agentgateway/releases/tag/v1.8.1) | yes | Images `cr.agentgateway.dev/controller:v1.8.1`, `cr.agentgateway.dev/agentgateway:v1.8.1`. CRD: AgentgatewayBackend/Model/Parameters/Policy. The controller watches `gateway.networking.k8s.io` resources (visible in the chart's RBAC), but the chart doesn't install the Gateway API CRDs, so they must be installed first (next row). |
| Gateway API CRDs | — (`standard-install.yaml`) | v1.7.1 | [gateway-api v1.7.1](https://github.com/kubernetes-sigs/gateway-api/releases/tag/v1.7.1) | — | CRDs only, no image. agentgateway 1.8.1 is built against v1.7.0. |
| pgvector | — (plain manifests) | 1.0.0 — `pgvector/pgvector:1.0.0-pg18` | [pgvector v1.0.0](https://github.com/pgvector/pgvector/releases/tag/v1.0.0) | yes | Postgres 18, shared by kagent, `rag-mcp`, `action-mcp` and `alert-bridge`. The lakehouse runs a second one from the same image. |
| MCP Python SDK | — | 2.4.0 (`mcp`) | [PyPI](https://pypi.org/project/mcp/2.4.0/) | — | Python package for the three MCP servers. |
| Service base images | — | `python:3.12.16-slim-trixie`, `ghcr.io/astral-sh/uv:0.13.13` | [Docker Hub](https://hub.docker.com/_/python), [uv](https://github.com/astral-sh/uv/releases/tag/0.13.13) | yes | Used by `services/Dockerfile`. Python packages are pinned in `uv.lock`. |
| Embedding model | — | `BAAI/bge-small-en-v1.5` through `fastembed` 0.10.0 | [PyPI](https://pypi.org/project/fastembed/0.10.0/), [model](https://huggingface.co/BAAI/bge-small-en-v1.5) | yes | 384 dimensions, 67 MB ONNX file (`Qdrant/bge-small-en-v1.5-onnx-Q`, revision pinned in `services/rag_mcp/assets.py`), runs on CPU inside `rag-mcp`. |
| Chaos Mesh | 2.8.10 | 2.8.10 | [chaos-mesh v2.8.10](https://github.com/chaos-mesh/chaos-mesh/releases/tag/v2.8.10) | yes | Repo `https://charts.chaos-mesh.org`; images at `cr.chaos-mesh.dev`, plus `chaos-coredns:v0.2.8` for DNSChaos. On kind, set the containerd runtime and socket `/run/containerd/containerd.sock` (CLAUDE.md §9). |
| Strimzi | 1.4.0 | 1.4.0 | [strimzi 1.4.0](https://github.com/strimzi/strimzi-kafka-operator/releases/tag/1.4.0) | yes | Repo `https://strimzi.io/charts` or `oci://quay.io/strimzi-helm/strimzi-kafka-operator`. The Kafka CRD only serves `kafka.strimzi.io/v1` (`v1beta2` is gone). |
| Flink operator | 1.16.1 | 1.16.1 | [flink-kubernetes-operator-1.16.1](https://downloads.apache.org/flink/flink-kubernetes-operator-1.16.1/) | yes | The Helm repo is Apache's release directory. The chart's default image is the commit tag `ghcr.io/apache/flink-kubernetes-operator:1c895a3`; override it to `apache/flink-kubernetes-operator:1.16.1` for readability (both have arm64). `archive.apache.org` keeps old releases. |
| Flink | — | 2.3.1 — `flink:2.3.1-java21` | [Docker Hub](https://hub.docker.com/_/flink), [PyPI](https://pypi.org/project/apache-flink/2.3.1/) | yes | PyFlink has no arm64 wheel for Linux and is built from source in `streaming/Dockerfile`. |
| ~~Spark operator~~ | 2.6.1 | 2.6.1 | [spark-operator v2.6.1](https://github.com/kubeflow/spark-operator/releases/tag/v2.6.1) | yes | **Not used** (ADR 0008): a job is one pod. |
| Spark | — | 4.1.4 — `apache/spark:4.1.4-java21-python3` | [Docker Hub](https://hub.docker.com/r/apache/spark/tags) | yes | Not the newest on purpose: Iceberg 1.12.0 has no runtime for 4.2 or 4.3. Kafka source `spark-sql-kafka-0-10_2.13` 4.1.4. |
| Iceberg | — | 1.12.0 | [Maven](https://repo1.maven.org/maven2/org/apache/iceberg/) | — | Java libraries: `iceberg-spark-runtime-4.1_2.13`, `iceberg-flink-runtime-2.3`, `iceberg-aws-bundle`. |
| Kafka | — | 4.4.0 — `quay.io/strimzi/kafka:1.4.0-kafka-4.4.0` | [Strimzi 1.4.0](https://github.com/strimzi/strimzi-kafka-operator/releases/tag/1.4.0) | yes | Default version of Strimzi 1.4.0. Flink connector `flink-sql-connector-kafka` 5.1.0-2.3. |
| Kafka client (Python) | — | 0.15.0 (`aiokafka`) | [PyPI](https://pypi.org/project/aiokafka/0.15.0/) | yes | Asyncio, like our services. Wheels for arm64 and amd64. Used by `change-publisher`. |
| Debezium | — | 3.8.0.Final (Postgres connector) | [Maven](https://repo1.maven.org/maven2/io/debezium/debezium-connector-postgres/) | — | A plugin inside our own image on top of the Strimzi Kafka image; `build` of Strimzi needs a registry. |
| ~~Drain3~~ | — | 0.9.11 | [PyPI](https://pypi.org/project/drain3/0.9.11/) | — | **Not used** (ADR 0013): `template_id` finds new templates. |
| Great Expectations | — | 1.25.0 | [PyPI](https://pypi.org/project/great-expectations/1.25.0/) | — | Checks run through Trino. |
| OpenLineage | — | 1.56.0 (`openlineage-spark_2.13`) | [Maven](https://repo1.maven.org/maven2/io/openlineage/openlineage-spark_2.13/) | — | Airflow uses the provider `apache-airflow-providers-openlineage`. |
| Marquez | — | 0.51.1 | [Docker Hub](https://hub.docker.com/r/marquezproject/marquez/tags) | no | Runs under emulation, only while lineage is checked (L17). |
| Airflow | 1.22.0 | 3.2.2 (chart default); latest Airflow core is 3.4.1 | [Helm chart](https://airflow.apache.org/docs/helm-chart/stable/), [Airflow 3.4.1](https://github.com/apache/airflow/releases/tag/3.4.1) | yes | Pinned 3.2.2 because that is the version chart 1.22.0 was tested with. Moving to 3.4.1 requires an ADR. The chart's postgresql subchart uses `bitnamilegacy/postgresql:16.1.0` (Bitnami legacy, no longer updated), so set `postgresql.enabled=false` and use the data profile's shared Postgres. |
| Trino | 1.45.0 | 484 | [trino 484](https://github.com/trinodb/trino/releases/tag/484), [charts](https://trinodb.github.io/charts/) | yes | Repo `https://trinodb.github.io/charts`. |
| Lakekeeper | 0.16.0 | v0.15.3 (chart default 0.15.1) | [lakekeeper v0.15.3](https://github.com/lakekeeper/lakekeeper/releases/tag/v0.15.3), [charts](https://lakekeeper.github.io/lakekeeper-charts/) | yes | Override `catalog.image.tag=v0.15.3` (latest patch release). |
| Object storage S3: SeaweedFS (replaces MinIO, ADR 0002) | 4.59.0 (`seaweedfs/seaweedfs`) | 4.59 | [seaweedfs 4.59](https://github.com/seaweedfs/seaweedfs/releases/tag/4.59), [helm](https://seaweedfs.github.io/seaweedfs/helm) | yes | Image `chrislusf/seaweedfs:4.59` (also at `ghcr.io/chrislusf/seaweedfs`). Local uses `allInOne` + `s3.enabled`. MinIO was dropped because upstream is archived and there is no official image anymore (L2, ADR 0002). |
| Feast | 0.69.0 (`feast-feature-server`) | 0.69.0 | [feast v0.69.0](https://github.com/feast-dev/feast/releases/tag/v0.69.0) | yes | Repo `https://feast-helm-charts.storage.googleapis.com`; image `quay.io/feastdev/feature-server:0.69.0`. Python SDK pinned to `feast==0.69.0`. |
| KFP | — (kustomize manifests, no official Helm chart) | 2.18.3 | [pipelines 2.18.3](https://github.com/kubeflow/pipelines/releases/tag/2.18.3) | yes | The standalone `manifests/kustomize/env/platform-agnostic` install includes SeaweedFS 4.54, MySQL 8.4.13 and Argo Workflows v4.1.7, all with arm64. `kfp.local` may not be needed (CLAUDE.md §9), but this can only be confirmed by running it for real in the ML phase. |
| MLflow | 1.11.7 (`community-charts/mlflow`, not an official chart) | 3.16.0 (chart default); latest MLflow is v3.19.0 | [mlflow v3.19.0](https://github.com/mlflow/mlflow/releases/tag/v3.19.0), [community-charts](https://community-charts.github.io/helm-charts/) | yes | MLflow has no official Helm chart. The chart's image is `burakince/mlflow:3.16.0` (includes Postgres and S3 drivers). The official image `ghcr.io/mlflow/mlflow:v3.19.0` also has arm64. Which image to use will be decided in the ML phase. |
| KServe | v0.21.0 (`oci://ghcr.io/kserve/charts/kserve-crd` + `kserve-resources`) | v0.21.0 | [kserve v0.21.0](https://github.com/kserve/kserve/releases/tag/v0.21.0) | yes | Uses RawDeployment, no Knative/Istio. `kserve/lgbserver` and `sklearnserver` v0.21.0 both have arm64. |
| vLLM | — | v0.35.0 (`vllm/vllm-openai:v0.35.0`) | [vllm v0.35.0](https://github.com/vllm-project/vllm/releases/tag/v0.35.0) | yes | Runs on the rented GPU machine (amd64 + CUDA), not on kind, so arm64 isn't required. The image has arm64 anyway. |

## Notes for later tasks

**a. Prometheus OTLP / remote-write receiver (P0-05, T9).** kube-prometheus-stack 96.9.1 (operator v0.96.0, Prometheus v3.17.0) supports both receivers:
- `prometheus.prometheusSpec.enableOTLPReceiver: true` becomes `enableOTLPReceiver` on the Prometheus CR. The endpoint is `/api/v1/otlp/v1/metrics`. Further tuning via `prometheus.prometheusSpec.otlp` (`promoteResourceAttributes`, `translationStrategy`, ...).
- `prometheus.prometheusSpec.enableRemoteWriteReceiver: true` enables `--web.enable-remote-write-receiver`, endpoint `/api/v1/write`. The Tempo metrics-generator needs this receiver.

**b. Tempo (P0-05, T10).** The maintained monolithic chart is `grafana-community/tempo` 3.2.2 (`grafana/tempo` is deprecated). Enabling the metrics-generator takes two parts:
- `tempo.metricsGenerator.enabled: true`, `tempo.metricsGenerator.remoteWriteUrl: http://<prometheus>:9090/api/v1/write` (or use `storage.remote_write`). `processor.service_graphs` / `processor.span_metrics` can be tuned.
- Enable processors per tenant: `tempo.overrides.defaults.metrics_generator.processors: [service-graphs, span-metrics]`.

Tempo 3.x replaced the ingester/compactor with `liveStore` / `backendScheduler` / `backendWorker`, so Tempo 2.x values examples no longer apply.

**c. OTel Demo minimal mode (P0-06, T11)** with chart 0.43.1. Installed and verified; the values in use are in `target/values/otel-demo.yaml`. Original notes:
```yaml
components:
  kafka: {enabled: false}
  accounting: {enabled: false}        # consumer Kafka
  fraud-detection: {enabled: false}   # consumer Kafka
  checkout:
    initContainers: []                # by default there is a wait-for-kafka initContainer, which hangs if Kafka is disabled
    envOverrides:
      - {name: KAFKA_ADDR, value: ""} # verified: checkout skips the producer when KAFKA_ADDR is empty
  agent: {enabled: false}             # 3 new AI (LLM) components in demo 3.x, not needed
  chatbot: {enabled: false}
  mcp: {enabled: false}
opentelemetry-collector: {enabled: false}  # use OpsPilot's collector
jaeger: {enabled: false}
prometheus: {enabled: false}
grafana: {enabled: false}
opensearch: {enabled: false}
default:
  envOverrides:
    - {name: OTEL_COLLECTOR_NAME, value: <OpsPilot collector service>.<namespace>}
```
- **Keep `astronomy-db`** (Postgres 19.0), because `product-catalog` needs it (initContainer `wait-for-astronomy-db`).
- `telemetry-docs`, `opamp-server` and `flagd-ui` can also be disabled to save RAM. All three are off; `cart` and `product-catalog` get an empty `OPAMP_SERVER_ENDPOINT`, and `frontend-proxy` runs fine without them.

**d. ArgoCD core (P0-04, T7).** `manifests/core-install.yaml` is available for v3.6.7 ([link](https://raw.githubusercontent.com/argoproj/argo-cd/v3.6.7/manifests/core-install.yaml)). The manifest includes the application-controller StatefulSet and the applicationset-controller, repo-server and redis Deployments; no server/UI/dex/notifications. Image `quay.io/argoproj/argocd:v3.6.7`.

**Other:**
- kagent 0.10.7 bundles a small Postgres. Profile `agent` uses the shared pgvector instance instead.
- S3 object storage is SeaweedFS (ADR 0002, replacing MinIO). Components that use S3 (Lakekeeper, Trino, Feast, MLflow, KFP, Loki/Tempo if moved to object storage) point at the SeaweedFS S3 endpoint.
