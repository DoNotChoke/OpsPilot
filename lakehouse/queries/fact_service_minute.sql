-- Requests and errors per team: the one that owned the service at that time.
SELECT d.owner, sum(f.requests) AS requests,
    round(100e0 * sum(f.errors) / sum(f.requests), 2) AS error_percent
FROM lake.gold.fact_service_minute f
JOIN lake.silver.dim_service d ON d.service = f.service
    AND f.minute >= d.valid_from AND (d.valid_to IS NULL OR f.minute < d.valid_to)
WHERE f.day BETWEEN DATE '2026-11-02' AND DATE '2026-11-08'
GROUP BY d.owner
ORDER BY requests DESC
