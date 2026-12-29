-- The suspects of the incidents of a week, and what speaks against each of them.
SELECT incident_id, service, alert_rank, alerts, callers_alerted, callees_alerted,
    round(error_ratio_5m, 2) AS errors, round(asked_error_ratio_5m, 2) AS errors_of_callers,
    round(p95_change_5m, 1) AS slower, round(minutes_since_change) AS minutes_since_change,
    trouble_after_change
FROM lake.features.feat_incident_candidate
WHERE day BETWEEN DATE '2026-11-02' AND DATE '2026-11-08'
ORDER BY incident_id, alert_rank NULLS LAST, service
