# Target system: OTel Demo shop

The shop that OpsPilot watches and repairs: [OpenTelemetry Demo](https://opentelemetry.io/docs/demo/) 3.2.0 (chart 0.43.1) in namespace `shop`, in minimal mode. It is part of profile `core`. Values are in `target/values/otel-demo.yaml`.

```bash
make up PROFILE=core
kubectl -n shop port-forward svc/frontend-proxy 8080:8080    # shop at http://localhost:8080
```
In Grafana (`make port-forward`): dashboard **Shop RED**, and Explore → Tempo → Service Graph.

## Services
The Deployment name, the Service name and `service.name` in telemetry are the same.

| Service | Role | Calls |
|---|---|---|
| `frontend-proxy` | Envoy, entry point | frontend, image-provider |
| `frontend` | Web UI and API (Next.js) | ad, cart, checkout, product-catalog, recommendation |
| `checkout` | Places orders (Go) | cart, currency, email, payment, product-catalog, shipping |
| `payment` | Charges cards | - |
| `cart` | Shopping cart | valkey-cart |
| `product-catalog` | Products (Go) | astronomy-db |
| `recommendation` | Suggests products (JVM) | product-catalog |
| `ad` | Ads (JVM) | - |
| `currency` | Converts prices | - |
| `shipping` | Shipping cost and tracking | quote |
| `quote` | Calculates shipping quotes (PHP) | - |
| `email` | Order confirmation | - |
| `image-provider` | Product images (nginx) | - |
| `flagd` | Feature flags | - |
| `astronomy-db` | Postgres | - |
| `valkey-cart` | Cart storage | - |
| `load-generator` | Locust, 5 simulated users | frontend-proxy, flagd |

Most services also call `flagd`. `image-provider`, `astronomy-db` and `valkey-cart` have no RED metrics of their own.

**Turned off:** kafka, accounting, fraud-detection (OpsPilot has its own Kafka in profile `data`); agent, chatbot, mcp (LLM features); telemetry-docs, opamp-server, flagd-ui; the bundled Collector, Jaeger, Prometheus, Grafana and OpenSearch; the headless-browser load.

## Feature flags
From the ConfigMap `flagd-config`, key `demo.flagd.json`. A flag is on when its `defaultVariant` is not `off`.

| Flag | Variants | Effect | Usable here |
|---|---|---|---|
| `adFailure` | off, on | Fail ad service | yes |
| `adHighCpu` | off, on | Triggers high cpu load in the ad service | yes |
| `adManualGc` | off, on | Triggers full manual garbage collections in the ad service | yes |
| `aiRunawayAgent` | off, on | Forces the agent to keep looping tool calls until it hits its recursion limit | no: AI services are off |
| `aiSlowResponse` | off, 10sec, 5sec | Slow LLM responses in the agent service | no: AI services are off |
| `cartFailure` | off, 10%, 100%, 25%, 50%, 75%, 90% | Fail cart service n% of the time | yes |
| `cartMetricCardinalityOverflow` | off, on | High-cardinality attribute on a cart metric | yes |
| `emailMemoryLeak` | off, 10000x, 1000x, 100x, 10x, 1x | Memory leak in the email service | yes |
| `emitRawPii` | off, on | Emit raw PII attributes from checkout and payment | yes |
| `failedReadinessProbe` | off, on | Readiness probe failure for cart service | yes |
| `imageSlowLoad` | off, 10sec, 5sec | Slow loading images in the frontend | no: needs a real browser |
| `intlShippingSlowdown` | off, 10sec, 5sec | Delays international shipping responses to simulate overseas shipping delay | yes |
| `kafkaConsumerDead` | off, on | Fraud-detection leaves the consumer group | no: Kafka is off |
| `kafkaQueueProblems` | off, 1sec, 3sec, 5sec | Slow down the fraud-detection consumer | no: Kafka is off |
| `loadGeneratorFloodHomepage` | off, on | Flood the frontend with a large amount of requests | yes |
| `paymentFailure` | off, 10%, 100%, 25%, 50%, 75%, 90% | Fail payment service charge requests n% | yes |
| `paymentUnreachable` | off, on | Payment service is unavailable | yes |
| `productCatalogFailure` | off, on | Fail product catalog service on a specific product | yes |
| `productCatalogLockContention` | off, on | Trigger lock contention on the product catalog database | yes |
| `recommendationCacheFailure` | off, on | Fail recommendation service cache | yes |
| `valkeyMemoryPressure` | off, on | Valkey maxmemory just below usage, so cart writes fail | yes |
| `webInteractionSlowdown` | off, 1200k, 300k, 600k | Slow third-party tag on every interaction | no: needs a real browser |

"Usable" means the target service is deployed. Only `paymentFailure` has been tried so far.

To toggle one, change its `defaultVariant` and save. flagd picks it up without a restart, usually within a minute:
```bash
kubectl -n shop edit configmap flagd-config
```

## Resetting the shop
ArgoCD does not self-heal the shop, so injected faults and remediations stay until the next git change or an explicit sync:
```bash
kubectl -n argocd patch application otel-demo --type merge -p '{"operation":{"sync":{}}}'
```
While the shop differs from git, `otel-demo` shows `OutOfSync` and `make up` waits for it. Reset it first.

## Scenario mapping (PROJECT §8.1)
All ten scenarios have a real target in this version.

| ID | Target | Injection here | Difference from PROJECT §8.1 |
|---|---|---|---|
| S01 | `payment` | NetworkChaos delay 800 ms | - |
| S02 | `product-catalog` | PodChaos kill | - |
| S03 | `checkout` | StressChaos memory | Limit is 64 Mi, so a small stress is enough |
| S04 | `recommendation` | StressChaos CPU | - |
| S05 | `currency` | Bad image tag | Works only because `selfHeal` is off |
| S06 | `payment` | Flag `paymentFailure` | Takes a percentage (`10%` to `100%`), not on/off. `paymentUnreachable` is a separate flag |
| S07 | `recommendation` | Flag `recommendationCacheFailure` | - |
| S08 | `ad` | Flag `adHighCpu` | - |
| S09 | `checkout` ↔ `payment` | NetworkChaos partition | - |
| S10 | `shipping` | DNSChaos | Breaks the lookup of `quote` |

S06 has been tried end to end. The Chaos Mesh scenarios are verified in P1-08.
