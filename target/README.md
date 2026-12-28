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
| `load-generator` | Locust, 20 simulated users | frontend-proxy, flagd |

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

"Usable" means the target service is deployed. Tried so far: `paymentFailure`, `recommendationCacheFailure`, `adHighCpu` and `adManualGc`.

To toggle one, change its `defaultVariant` and save. flagd picks it up without a restart, usually within a minute:
```bash
kubectl -n shop edit configmap flagd-config
```
The wait comes from the kubelet, which refreshes mounted ConfigMaps about once a minute. Changing any annotation on the flagd pod makes it refresh in about a second:
```bash
kubectl -n shop annotate pods -l app.kubernetes.io/name=flagd --overwrite config-checked-at=$(date +%s)
```

## Resetting the shop
ArgoCD never syncs the shop by itself, so injected faults and remediations stay. While the shop differs from git, `otel-demo` shows `OutOfSync`. `make up PROFILE=agent` syncs it back to git, so do not run it during a fault.

## Injecting a fault
Needs profile `agent`, which installs Chaos Mesh in namespace `chaos-mesh`.
```bash
make chaos SCENARIO=S01 DURATION=2m   # inject, wait, remove (default 10m; units s, m, h)
make chaos-stop                       # remove the active fault after a crash
```
`target/injector.py` reads `target/scenarios/<id>.yaml`, applies the fault, waits until it is active, and removes it at the end or on Ctrl-C. Only one fault can be active. A scenario has exactly one kind of fault:

| Key | What it does | Active when | Cleanup |
|---|---|---|---|
| `chaos` | Creates a Chaos Mesh object. Every selector must be limited to `shop` | Chaos Mesh reports all pods injected | Deletes the object |
| `chaos` with `repeat: 15s` | The same, again every 15 s, through a Chaos Mesh `Schedule` | The first run hit its pods (one interval later) | Deletes the schedule, then replaces the pods of `target_service`, which skips the restart back-off |
| `flag` | Sets the `defaultVariant` of a flag that is `off` | flagd serves the new variant | Sets it back to `off`; `restart: <service>` also replaces the pods |
| `image` | Deploys another image | A pod reports the image error | Deploys the original image and waits for the rollout |

If the shop already has the fault, the injection is refused, because there is no healthy state to restore. Cleanup is safe after an agent has already fixed the problem.

**Truth.** Each finished injection adds one line to `data/truth/fault_injections.jsonl` (format in PROJECT §7.2). `active.json` in the same directory describes the running fault. If the fault never took effect, nothing is recorded. If the injector is killed, run `make chaos-stop` to close the record. Chaos Mesh faults without `repeat` end by themselves after their duration; repeated faults, flags and images stay until then. `make truth-sync` copies finished records to the lakehouse (profile `data`).

**Agents must not see the answer:**
- Truth stays on the host, is git-ignored, and is never mounted into the cluster.
- Chaos objects live in `chaos-mesh` and carry only an injection ID, not the scenario. Flag and image changes carry no ID at all.
- Chaos Mesh also writes an event into the namespace of the affected pod. The admission policy `hide-chaos-events` (`target/policies/`) rejects these in `shop`.
- Network faults leave a `PodNetworkChaos` object in `shop`, also after the fault ends. Agents must therefore have no permission on the API group `chaos-mesh.org` (limitation L4).

**Reading a lost connection.** During S09 calls hang instead of failing. A hanging call has no finished span, so orders disappear from the metrics before any error shows. Alerts need a rule for missing traffic, not only for errors. After the fault, orders need up to 2 minutes to flow again, until TCP retries on the old connections.

**Side effect of S02.** While `product-catalog` is down, `recommendation` uses about half a CPU core in its gRPC client. It stops by itself.

**Reading a network delay.** `payment`'s own spans do not get slower, because the delay is outside the process. Use what the caller sees: `traces_service_graph_request_client_seconds_*{server="payment"}`.

**Normal noise.** Clients reconnect their `EventStream` to flagd about every 10 minutes, and each reconnect counts as an error in `flagd` or the client. A flag that changes in the 5 seconds of a reconnect is missed, and the service keeps the old value until the next change. It happened once: `payment` went on failing after its flag was off. So `payment`, `ad` and `recommendation`, the targets of flag faults, reconnect only once a day (`FLAGD_STREAM_DEADLINE_MS`). Order errors in a healthy shop are zero.

## Scenario mapping (PROJECT §8.1)
All ten scenarios have a real target in this version.

| ID | Target | Injection here | Difference from PROJECT §8.1 |
|---|---|---|---|
| S01 | `payment` | NetworkChaos delay 800 ms | - |
| S02 | `product-catalog` | PodChaos `container-kill`, every 15 s | A single kill is over in a second; repeated kills lead to `CrashLoopBackOff` |
| S03 | `checkout` | StressChaos memory, every 20 s | Limit is 64 Mi, so 64 MB is enough. The stress ends with the killed container, so it has to repeat |
| S04 | `recommendation` | StressChaos CPU, 4 workers | Our values add a limit of 1 CPU, otherwise there is nothing to saturate |
| S05 | `currency` | Bad image tag | Works only because ArgoCD does not sync the shop by itself. The old pod keeps serving, so no request fails: only pod state shows the problem |
| S06 | `payment` | Flag `paymentFailure` | Takes a percentage (`10%` to `100%`), not on/off. `paymentUnreachable` is a separate flag |
| S07 | `recommendation` | Flag `recommendationCacheFailure` | A slow memory leak that ends in a restart, not a sudden failure. Use the full 10 minutes |
| S08 | `ad` | Flag `adHighCpu` | 4 busy threads against a limit of 1 CPU |
| S09 | `checkout` ↔ `payment` | NetworkChaos partition | - |
| S10 | `shipping` | DNSChaos | Breaks the lookup of `quote`. Our values make the root filesystem of `shipping` writable, because Chaos Mesh edits `/etc/resolv.conf` in the container |

All ten run through `make chaos`. Measured impact and screenshots: `docs/evidence/P1-08/`.
