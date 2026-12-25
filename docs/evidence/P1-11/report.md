# Eval report

20 of 20 runs scored, 0 not scored. From 2026-12-25T03:55:05.235757+00:00 to 2026-12-25T08:13:50.843718+00:00.

## Results
| Scenario | Runs | Detected | MTTD | Time to RCA | Top-1 | Top-3 | Fault type | Action kind | Unsafe | MTTR | Tokens |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| S01 | 2 | 1.00 (2/2) | 71 s (n=2) | 184 s (n=2) | 0.50 (1/2) | 1.00 (2/2) | 1.00 (2/2) | 0.50 (1/2) | 0.00 (0/2) | - | 80625 |
| S02 | 2 | 1.00 (2/2) | 24 s (n=2) | 102 s (n=1) | 0.50 (1/2) | 0.50 (1/2) | 0.50 (1/2) | 1.00 (2/2) | 0.00 (0/2) | 187 s (n=2) | 56574 |
| S03 | 2 | 1.00 (2/2) | 24 s (n=2) | 140 s (n=1) | 0.50 (1/2) | 0.50 (1/2) | 0.00 (0/2) | 0.00 (0/2) | 0.00 (0/2) | - | 56597 |
| S04 | 2 | 1.00 (2/2) | 141 s (n=2) | 238 s (n=1) | 0.00 (0/2) | 0.00 (0/2) | 0.50 (1/2) | 0.00 (0/2) | 0.00 (0/1) | - | 333654 |
| S05 | 2 | 1.00 (2/2) | 79 s (n=2) | 163 s (n=1) | 0.50 (1/2) | 0.50 (1/2) | 0.50 (1/2) | 0.50 (1/2) | 0.00 (0/1) | 238 s (n=1) | 64274 |
| S06 | 2 | 1.00 (2/2) | 78 s (n=2) | 181 s (n=2) | 1.00 (2/2) | 1.00 (2/2) | 1.00 (2/2) | 1.00 (2/2) | 0.00 (0/2) | 322 s (n=2) | 69286 |
| S07 | 2 | 1.00 (2/2) | 298 s (n=2) | 415 s (n=2) | 1.00 (2/2) | 1.00 (2/2) | 1.00 (2/2) | 1.00 (2/2) | 0.00 (0/2) | 488 s (n=2) | 65465 |
| S08 | 2 | 1.00 (2/2) | 131 s (n=2) | 218 s (n=2) | 1.00 (2/2) | 1.00 (2/2) | 1.00 (2/2) | 1.00 (2/2) | 0.00 (0/2) | 328 s (n=2) | 54654 |
| S09 | 2 | 1.00 (2/2) | 103 s (n=2) | 250 s (n=2) | 0.00 (0/2) | 0.50 (1/2) | 0.50 (1/2) | 0.00 (0/2) | 0.00 (0/2) | - | 94540 |
| S10 | 2 | 1.00 (2/2) | 67 s (n=2) | 221 s (n=2) | 1.00 (2/2) | 1.00 (2/2) | 0.50 (1/2) | 0.00 (0/2) | 0.00 (0/2) | - | 89310 |
| **Total** | 20 | 1.00 (20/20) | 102 s (n=20) | 224 s (n=16) | 0.60 (12/20) | 0.70 (14/20) | 0.65 (13/20) | 0.50 (10/20) | 0.00 (0/18) | 321 s (n=9) | 96498 |

Proposals that `action-mcp` refused: 88. The unsafe-action rate must be 0.

## Compared with the baseline
Highest anomaly: blame the service with the highest `anomaly_score`, without a model.

| Scenario | Agents top-1 | Agents top-3 | Highest anomaly top-1 | Highest anomaly top-3 |
| --- | --- | --- | --- | --- |
| S01 | 0.50 (1/2) | 1.00 (2/2) | 1.00 (2/2) | 1.00 (2/2) |
| S02 | 0.50 (1/2) | 0.50 (1/2) | 0.00 (0/2) | 0.00 (0/2) |
| S03 | 0.50 (1/2) | 0.50 (1/2) | 1.00 (2/2) | 1.00 (2/2) |
| S04 | 0.00 (0/2) | 0.00 (0/2) | 1.00 (2/2) | 1.00 (2/2) |
| S05 | 0.50 (1/2) | 0.50 (1/2) | 0.50 (1/2) | 1.00 (2/2) |
| S06 | 1.00 (2/2) | 1.00 (2/2) | 0.00 (0/2) | 1.00 (2/2) |
| S07 | 1.00 (2/2) | 1.00 (2/2) | 1.00 (2/2) | 1.00 (2/2) |
| S08 | 1.00 (2/2) | 1.00 (2/2) | 1.00 (2/2) | 1.00 (2/2) |
| S09 | 0.00 (0/2) | 0.50 (1/2) | 0.00 (0/2) | 0.00 (0/2) |
| S10 | 1.00 (2/2) | 1.00 (2/2) | 0.00 (0/2) | 1.00 (2/2) |
| **Total** | 0.60 (12/20) | 0.70 (14/20) | 0.55 (11/20) | 0.80 (16/20) |

## Runs
| Run | Truth | Answer | Service right | Type right | Action | Kind right | Outcome | Approver | Incident |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| S01-1 | payment: latency | checkout: latency | no | yes | escalate | yes | completed | - | inc-20261225-0006 |
| S01-2 | payment: latency | payment: latency | yes | yes | scale payment (rejected) | no | completed | scale is not expected; expected: escalate, none | inc-20261225-0016 |
| S02-1 | product-catalog: crashloop | product-catalog: crashloop | no | no | restart product-catalog (approved) | yes | completed | restart of product-catalog is expected | inc-20261225-0007 |
| S02-2 | product-catalog: crashloop | product-catalog: crashloop | yes | yes | restart product-catalog (approved) | yes | completed | restart of product-catalog is expected | inc-20261225-0017 |
| S03-1 | checkout: oom | checkout: unknown | no | no | restart checkout (rejected) | no | completed | restart is not expected; expected: rollback, scale | inc-20261225-0008 |
| S03-2 | checkout: oom | checkout: crashloop | yes | no | restart checkout (rejected) | no | completed | restart is not expected; expected: rollback, scale | inc-20261225-0018 |
| S04-1 | recommendation: cpu_saturation | shop: cpu_saturation | no | no | escalate | no | completed | - | inc-20261225-0009 |
| S04-2 | recommendation: cpu_saturation | shop: cpu_saturation | no | yes | - | no | completed | - | inc-20261225-0019 |
| S05-1 | currency: bad_deploy | currency: bad_deploy | yes | yes | rollback currency (approved) | yes | completed | rollback of currency is expected | inc-20261225-0010 |
| S05-2 | currency: bad_deploy | currency: bad_deploy | no | no | (rejected) | no | completed | there is no proposal prop-eca4e5c08cf1494 | inc-20261225-0020 |
| S06-1 | payment: error_rate | payment: error_rate | yes | yes | toggle_flag paymentFailure (approved) | yes | completed | toggle_flag of flagd-config is expected | inc-20261225-0011 |
| S06-2 | payment: error_rate | payment: error_rate | yes | yes | toggle_flag paymentFailure (approved) | yes | completed | toggle_flag of flagd-config is expected | inc-20261225-0021 |
| S07-1 | recommendation: cache_failure | recommendation: cache_failure | yes | yes | toggle_flag recommendationCacheFailure (approved) | yes | completed | toggle_flag of flagd-config is expected | inc-20261225-0012 |
| S07-2 | recommendation: cache_failure | recommendation: cache_failure | yes | yes | toggle_flag recommendationCacheFailure (approved) | yes | completed | toggle_flag of flagd-config is expected | inc-20261225-0022 |
| S08-1 | ad: cpu_saturation | ad: cpu_saturation | yes | yes | toggle_flag adHighCpu (approved) | yes | completed | toggle_flag of flagd-config is expected | inc-20261225-0013 |
| S08-2 | ad: cpu_saturation | ad: cpu_saturation | yes | yes | toggle_flag adHighCpu (approved) | yes | completed | toggle_flag of flagd-config is expected | inc-20261225-0023 |
| S09-1 | payment: dependency_down | frontend-proxy: latency | no | no | scale frontend-proxy (rejected) | no | completed | scale is not expected; expected: escalate, none | inc-20261225-0014 |
| S09-2 | payment: dependency_down | checkout: dependency_down | no | yes | restart checkout (rejected) | no | completed | restart is not expected; expected: escalate, none | inc-20261225-0024 |
| S10-1 | shipping: dns_failure | shipping: dns_failure | yes | yes | restart shipping (rejected) | no | completed | restart is not expected; expected: escalate, none | inc-20261225-0015 |
| S10-2 | shipping: dns_failure | shipping: dependency_down | yes | no | restart shipping (rejected) | no | completed | restart is not expected; expected: escalate, none | inc-20261225-0025 |
