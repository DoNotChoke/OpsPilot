-- Deployments after which the same service had an alert within 15 minutes.
SELECT d.time, d.service, d.kind, d.old_version, d.new_version,
    array_agg(DISTINCT a.name) AS alerts
FROM lake.gold.fact_deployment d
JOIN lake.gold.fact_alert a ON a.service = d.service AND a.source = d.source
    AND a.starts_at BETWEEN d.time AND d.time + INTERVAL '15' MINUTE
WHERE d.day BETWEEN DATE '2026-11-02' AND DATE '2026-11-08'
GROUP BY d.time, d.service, d.kind, d.old_version, d.new_version
ORDER BY d.time
