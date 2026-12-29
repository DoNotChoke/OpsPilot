-- The state of one service every five minutes around a bad moment, compared with the hour before.
SELECT moment, requests_change_5m, error_ratio_5m, asked_error_ratio_5m, p95_change_5m,
    memory_share_5m, new_templates_15m, minutes_since_change, trouble_after_change
FROM lake.features.feat_service_window
WHERE day = DATE '2026-11-05' AND source = 'generator' AND service = 'ad'
    AND moment BETWEEN TIMESTAMP '2026-11-05 14:45:00 UTC' AND TIMESTAMP '2026-11-05 15:30:00 UTC'
    AND minute(moment) % 5 = 0
ORDER BY moment
