# Evidence P1-03 kagent + agent smoke

The version check (T13), the install with a stub model (T18), and the question to the real model (T27).

## "List failing pods in namespace shop" (2026-12-24)
With S05 active, so that one pod of `currency` cannot pull its image. In the kagent UI:

![k8s-smoke names the failing pod](k8s-smoke.png)

The same question ten times over A2A, four at a time, during the same fault:

| | |
|---|---|
| Names the failing pod and its reason | 10 of 10 |
| Looked it up first | 10 of 10: nine with `k8s_get_resources`, one with `k8s_get_events` |
| Time for an answer | 8.6 to 26.5 s |

In a healthy shop it says that no pod is failing (`tests/integration/test_model.py`).

A trace of one question in Tempo, 11.4 s:
```
kagent-controller | POST /api/a2a/kagent/k8s-smoke/    | 11422 ms
k8s_smoke         | invoke_agent k8s_smoke             | 11404 ms
k8s_smoke         | generate_content default           |  8011 ms | 1244 tokens in, 794 out
k8s_smoke         | execute_tool k8s_get_resources     |    45 ms
k8s_smoke         | generate_content default           |  3323 ms | 2651 tokens in, 350 out
```
Nearly all of the time is the model, mostly thinking before the first call. The spans of the gateway are in traces of their own (L7).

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

## kagent runs on Kubernetes 1.37 (2026-12-23)
`make up PROFILE=agent`: all 19 applications Synced/Healthy, also after `make down` (44 s) and `make up` (42 s).

```
NAME                               TYPE          RUNTIME   READY   ACCEPTED
agent.kagent.dev/approval-child    Declarative   go        True    True
agent.kagent.dev/approval-parent   Declarative   go        True    True
agent.kagent.dev/k8s-smoke         Declarative   go        True    True
```

`make status`: 5.65 of 11 GiB requested; `kagent` 728 Mi, `postgres` 256 Mi.

## A read-only tool call through the gateway
`k8s-smoke`, told by the test to call `k8s_get_resources` for pods in `shop`. The masked IP shows that the result passed the gateway:
```
NAME                              READY   STATUS    RESTARTS   AGE   IP
ad-59c9d4b86-bgg2z                1/1     Running   0          36m   <masked>
astronomy-db-7b88bbc879-hkp7t     1/1     Running   0          36m   <masked>
```

`kubectl auth can-i` for the ServiceAccount that makes the calls, `kagent-tools`:

| Namespace | Action | Allowed |
|---|---|---|
| shop | list pods, get pods/log, get deployments | yes |
| shop | patch deployments, delete pods, create pods/exec | no |
| shop, kagent | get secrets | no |
| shop | list podnetworkchaos.chaos-mesh.org | no |
| chaos-mesh | list networkchaos.chaos-mesh.org, get pods/log | no |
| kube-system | list pods | no |

The agents' own ServiceAccounts are refused all of the "no" rows as well.

## Approvals over A2A
The `notes` server records every call that really ran.

| Asked | Decision | Task | Tool ran |
|---|---|---|---|
| child | approve | completed | yes |
| child | reject | completed, "rejected by user" | no |
| child | the text "approve" | not an approval | no |
| parent | approve | completed | yes |
| parent | reject, at the parent only | completed, but the child stays `input-required`; a late approval at the child **runs the tool** | no, then yes |
| parent | reject, at the child and the parent | both completed | no |

The fifth row is limitation L5. The message format is in `agents/README.md`.

## Tests
`make test`: 210 passed. `make test-int`: 87 of 88 passed; the S01 chaos test averaged over calls from before the fault. After fixing the test it passed twice, and the kagent and gateway tests passed again after `make down` and `make up`.
