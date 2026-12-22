# Evidence P1-03 kagent + agent smoke

In progress. This file holds the version check (T13); the install follows in T18 and T27.

## Images of the Phase 1 platform have arm64
`uv run python scripts/check_arm64.py` on the kagent, agentgateway, pgvector and Chaos Mesh lines of `scripts/arm64-images.txt` (2026-12-22):

| Component | Image | Platform | arm64 |
|---|---|---|---|
| kagent | `ghcr.io/kagent-dev/kagent/controller:0.10.7` | linux/amd64, linux/arm64 | yes |
| kagent | `ghcr.io/kagent-dev/kagent/ui:0.10.7` | linux/amd64, linux/arm64 | yes |
| kagent | `ghcr.io/kagent-dev/kagent/tools:0.3.2` | linux/amd64, linux/arm64 | yes |
| kagent | `ghcr.io/kagent-dev/kagent/golang-adk:0.10.7` | linux/amd64, linux/arm64 | yes |
| kagent | `ghcr.io/kagent-dev/kagent/app:0.10.7` | linux/amd64, linux/arm64 | yes |
| agentgateway | `cr.agentgateway.dev/controller:v1.8.1` | linux/amd64, linux/arm64 | yes |
| agentgateway | `cr.agentgateway.dev/agentgateway:v1.8.1` | linux/amd64, linux/arm64 | yes |
| pgvector | `pgvector/pgvector:1.0.0-pg18` | linux/amd64, linux/arm64 | yes |
| chaos-mesh | `cr.chaos-mesh.dev/chaos-mesh/chaos-mesh:v2.8.10` | linux/amd64, linux/arm64 | yes |
| chaos-mesh | `cr.chaos-mesh.dev/chaos-mesh/chaos-daemon:v2.8.10` | linux/amd64, linux/arm64 | yes |
| chaos-mesh | `cr.chaos-mesh.dev/chaos-mesh/chaos-dashboard:v2.8.10` | linux/amd64, linux/arm64 | yes |
| chaos-mesh | `cr.chaos-mesh.dev/chaos-mesh/chaos-coredns:v0.2.8` | linux/amd64, linux/arm64 | yes |

Total 12 images: yes 12, no 0, unknown 0
