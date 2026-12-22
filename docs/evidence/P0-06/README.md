# Evidence P0-06 — OTel Demo shop + flagd (2026-12-22)

Environment: kind `opspilot` (Kubernetes v1.37.0, arm64) on OrbStack, chart `opentelemetry-demo` 0.43.1.

## 1. Clean rebuild: 13m25s, no manual steps
Most of the time is image downloads.
```text
$ time (make cluster-down && make cluster-up && make up PROFILE=core)
All 7 applications Synced/Healthy: dashboards, kube-prometheus-stack, loki, otel-collector, otel-demo, root-core, tempo
13:25.51 total
```

## 2. Budget: 4.26 GiB of 6 GiB with the shop
```text
Profile: core (budget 6.0 GiB)

NAMESPACE                 PODS      REQUESTS
observability                9       2056 Mi
shop                        17       1356 Mi
argocd                       4        656 Mi
kube-system                  8        290 Mi
local-path-storage           1          0 Mi
--------------------------------------------
TOTAL                       39      4.26 GiB / 6.0 GiB (71%) OK
```
All 41 images on the node are `arm64`; nothing is emulated.

## 3. Integration tests on the rebuilt cluster
`make test-int`: 15 passed. They cover the frontend returning 200, traces, logs and metrics from the shop, the checkout path in the service graph, and that `target/README.md` lists exactly the deployed services and flags.

## 4. Service graph
Edges seen in a 2-minute window (client, server, requests):
```text
load-generator -> frontend-proxy  107
recommendation -> product-catalog  10
frontend -> ad  8
frontend -> checkout  4
load-generator -> flagd  12
product-catalog -> astronomy-db database 131
frontend -> recommendation  10
frontend-proxy -> frontend  117
checkout -> flagd  9
cart -> flagd  61
cart -> valkey-cart database 115
user -> flagd virtual_node 115
frontend -> product-catalog  110
frontend -> cart  45
checkout -> shipping  9
checkout -> product-catalog  12
checkout -> cart  9
checkout -> currency  17
shipping -> quote  4
checkout -> payment  3
checkout -> email  4
```
![Service graph](service-graph.png)

## 5. Shop RED dashboard
Taken four minutes after the shop started. The errors on the left are from start-up, before every service was ready; the ratio is 0% afterwards.

![Shop RED](shop-red.png)

## 6. A flag injects a fault at runtime
Patching `defaultVariant` of `paymentFailure` to `100%` in the ConfigMap `flagd-config`:
```text
before      {"value":0,"key":"paymentFailure","variant":"off"}
after 6 s   {"value":1,"key":"paymentFailure","variant":"100%"}
otel-demo   OutOfSync   Healthy          # ArgoCD leaves the change in place
```
`payment` then logged "Payment request failed. Invalid token." and its Charge spans had status ERROR. After setting the flag back to `off`, no service reported errors. The reset command in `target/README.md` was tested as well (`OutOfSync` → `Synced`).
