# Evidence P2-03 Historical generator

2026-12-28, `kind-opspilot`, profile `data`. First the healthy days alone (T41), then with everything that goes wrong in them (T42).

## Healthy days that look like the shop (T41)
The profile is one hour of the running shop, 03:05 to 04:05 UTC: 31,422 complete traces of 16 kinds.

```
$ python -m generator run --days 90
otel.spans      6221351 lines    53.7 MB per day
otel.logs       1424285 lines    13.6 MB per day
otel.metrics    6609600 lines     4.3 MB per day
90 days: 6.44 GB in 168 s
```
The limit is 10 GB. SeaweedFS used up to 499 of 768 MiB while writing.

Four weeks of it, read back from the bucket. Calls per minute are shown after `scale` and the rhythm are taken out. `!` would mark a difference of more than 10%:
```
28 days from 2026-11-02, 0.091 of the shop's traffic
in each pair the shop is left, the generated days are right
                           calls/min               p50 ms               p99 ms
ad                   22.05     22.18      1.28      1.27      4.26      4.40
cart                165.87    165.66      0.82      0.82      3.39      3.39
checkout             15.02     15.03     29.38     29.70     72.24     73.69
currency             42.03     41.94      0.02      0.02      0.10      0.10
email                14.92     14.93      1.96      1.97     10.53     10.42
flagd               430.08    429.51      0.08      0.08      0.61      0.61
frontend            273.23    273.09      5.32      5.40     51.87     52.29
frontend-proxy      273.23    273.09      5.88      5.91     52.25     53.01
load-generator      217.07    217.02      9.11      9.12     96.34     96.37
payment              14.92     14.93      0.31      0.31      3.72      3.80
product-catalog     286.73    286.39      3.93      3.95     20.85     21.21
quote                14.92     14.93      0.17      0.17      1.07      1.10
recommendation       22.92     22.94      4.69      4.77     14.35     14.65
shipping             29.83     29.86      0.81      0.81      3.71      3.81
```

## The same bytes again
- 9 November made alone, with 2 processes instead of 6 and into a folder: all 72 files are equal to those of the 90 days in the bucket.
- `tests/test_generator.py`, 16 passed. For any seed, day, hour and size (hypothesis) the lines fit the contracts of T36, start in their hour and come out the same twice.
- `tests/integration/test_generator_landing.py`, 2 passed. An hour written twice is the same object, and the key of the generator gets 403 on `lake` and `truth`.

## How sure the measured p99 is
Of the same real hour, first and second half: `quote` 0.72 and 1.70 ms, `shipping` 3.03 and 5.21, `checkout` 62 and 79. So the generated weeks are closer to the measured hour than two half hours of the shop are to each other.

## What goes wrong in them (T42)
The 90 days again, with incidents, defects and the release:
```
$ python -m generator check --days 90
                               configured       made      found       count
spans sent twice                   0.0100     0.0100     0.0100      646472
late spans                         0.0100     0.0100     0.0100      646717
requests of the hottest user       0.2000     0.1998     0.1998      422234
hours with a wrong clock           0.0500     0.0500     0.0500         108
logs in JSON                       0.5000     0.4989     0.4989     7064099

70 days without incidents, 0.091 of the shop's traffic
in each pair the shop is left, the generated days are right
                           calls/min               p50 ms               p99 ms
ad                   22.05     22.12      1.28      1.27      4.26      4.39
cart                165.87    165.19      0.82      0.83      3.39      3.41
checkout             15.02     14.98     29.38     29.72     72.24     73.78
currency             42.03     41.77      0.02      0.02      0.10      0.10
email                14.92     14.87      1.96      1.97     10.53     10.43
flagd               430.08    429.53      0.08      0.08      0.61      0.61
frontend            273.23    272.80      5.32      5.40     51.87     52.17
frontend-proxy      273.23    272.80      5.88      5.91     52.25     52.93
load-generator      217.07    217.14      9.11      9.11     96.34     96.12
payment              14.92     14.87      0.31      0.31      3.72      3.82
product-catalog     286.73    286.11      3.93      3.94     20.85     21.18
quote                14.92     14.87      0.17      0.17      1.07      1.13
recommendation       22.92     22.94      4.69      4.76     14.35     14.53
shipping             29.83     29.75      0.81      0.81      3.71      3.78

product-catalog 3.3.0: p50 3.94 -> 5.89 ms since 2026-11-30
```
`made` was counted by the generator, `found` by reading the files again. No line is marked, so all rates are within 10%, and as many defects were found as were made.

The first run of this check failed, rightly: for two of the five, made and found were not equal (JSON logs: 0.4996 and 0.4989). The generator had also counted requests that failed before a span named their user, and a log of `shipping` that has no text. It counts only visible defects now.

## Incidents spread to the callers
Median over the 27 incidents of each type. `p95` compares the time inside the incident with the rest of the same hours; the numbers come from the files in the bucket:
```
                      broken service         its callers      frontend-proxy
                     errors      p95     errors      p95     errors      p95
bad_deploy            32.0%     0.9x       4.2%     0.9x       2.6%     1.0x
cache_failure          0.0%     2.5x       0.0%     1.2x       0.0%     1.2x
cpu_saturation         0.0%     3.6x       0.0%     1.2x       0.0%     1.0x
crashloop              0.0%     0.9x      30.3%     0.8x       5.8%     0.9x
dependency_down        0.0%     1.0x       9.2%   162.4x       7.6%   113.3x
dns_failure          100.0%    16.1x       8.7%     2.9x       5.8%     1.8x
error_rate            54.5%     0.8x      25.8%     0.9x       5.0%     0.9x
kafka_lag              0.0%     2.6x       0.0%     1.2x       0.0%     1.0x
latency                0.0%     1.0x       0.0%    39.9x       0.0%    36.8x
oom                    0.0%     1.0x      26.8%     0.8x       2.5%     0.9x
```
With `latency`, `crashloop`, `oom` and `dependency_down` the broken service itself looks healthy in its own spans, as in S01, S02 and S09: only its callers notice.

## Truth
```
$ SELECT fault_type, count(*), with a change, with a decoy FROM truth.shop.fault_injections WHERE injection_id LIKE 'gen-%'
bad_deploy       27  27  0      dns_failure  27  15  2
cache_failure    27  16  2      error_rate   27  16  1
cpu_saturation   27  10  6      kafka_lag    27  15  5
crashloop        27   9  4      latency      27  18  2
dependency_down  27  15  5      oom          27  10  8
```
151 of 270 faults come with a change of the broken service. There are 694 changes in all, so most of them are harmless or take something back. The 92 real records are untouched.

`tests/integration/test_truth.py`, 28 passed: generated records are replaced without touching real ones, and agents still see nothing. `tests/test_generator_trouble.py` looks for ids, fault types and words of the injector in everything that goes to `landing`, for all ten types, and finds none.

## One day of `large`
```
$ python -m generator run --size large --days 1 --first 2026-10-05 --out /tmp/t42-large
otel.spans       910497 lines  601.09 MB per day
otel.logs         18711 lines  119.33 MB per day
otel.metrics     299520 lines   17.68 MB per day
1 days: 0.74 GB in 27 s
```
Written to a folder on the Mac. 90 days would be about 60 GB; they only run on EKS.

## A wrong clock in the real shop
The first check found a wrong clock in every hour instead of 5%. The reason was in the measured hour: the clock of `quote` was 164 s behind (docs/limitations.md, L9), and T41 had copied that into all days. `measure` now moves such calls back into their caller, and the profile in git is corrected. T48 and T49 will meet the same in real data.
