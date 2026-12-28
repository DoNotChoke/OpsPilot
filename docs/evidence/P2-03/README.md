# Evidence P2-03 Historical generator

2026-12-28, `kind-opspilot`, profile `data`. T42 (defects, incidents, drift) follows.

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
