-- Incidents, and what was deployed in the services involved during the 30 minutes before.
SELECT i.opened_at, i.severity, i.first_service, i.services, cardinality(i.alerts) AS alerts,
    array_agg(DISTINCT d.service || ' ' || d.kind) FILTER (WHERE d.service IS NOT NULL) AS changed
FROM lake.gold.fact_incident i
LEFT JOIN lake.gold.fact_deployment d ON contains(i.services, d.service) AND d.source = i.source
    AND d.time BETWEEN i.opened_at - INTERVAL '30' MINUTE AND i.opened_at
WHERE i.day BETWEEN DATE '2026-11-02' AND DATE '2026-11-08'
GROUP BY i.incident_id, i.opened_at, i.severity, i.first_service, i.services, i.alerts
ORDER BY i.opened_at
