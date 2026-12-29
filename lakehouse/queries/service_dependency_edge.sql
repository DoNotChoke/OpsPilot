-- Who called whom on a day: calls per minute, errors, and how long callers waited at worst.
SELECT caller, service, round(sum(requests) / 1440e0, 1) AS per_minute,
    round(100e0 * sum(errors) / sum(requests), 2) AS error_percent,
    round(approx_percentile(p50_ms, 0.5), 1) AS usual_ms, round(max(p99_ms), 1) AS worst_ms
FROM lake.gold.service_dependency_edge
WHERE day = DATE '2026-11-04'
GROUP BY caller, service
ORDER BY per_minute DESC
