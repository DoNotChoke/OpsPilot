-- Which alerts a service had, how often, and for how long.
SELECT source, service, name, count(*) AS alerts,
    round(avg(date_diff('second', starts_at, ends_at)) / 60e0, 1) AS minutes
FROM lake.gold.fact_alert
GROUP BY source, service, name
ORDER BY alerts DESC, service, name
LIMIT 20
