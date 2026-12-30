# Features and labels

What the models of Phase 3 learn from (P2-06). The jobs are in `lakehouse/spark/features.py`; the contracts in `contracts/features/` give the columns of the tables and the text below, and a test compares both.

| Table | One row per | Written by |
|---|---|---|
| `lake.features.feat_service_window` | service and minute | `make spark JOB=feat_service_window DAY=...` |
| `lake.features.feat_incident_candidate` | incident and suspect | `make spark JOB=feat_incident_candidate DAY=...` |
| `lake.silver.log_templates` | service and template, with its first time | `make spark JOB=log_templates DAY=...` (always all days) |
| `truth.shop.incident_labels` | incident and suspect, with the answer | `make labels` |

`make spark JOB=features DAY=... DAYS=n` runs the first two. They need silver and gold of the same days and of the day before.

## No look into the future

A row at `moment` holds only what was known before that time:

- A record becomes known when it arrived **and** was over. So a request that takes 90 seconds counts from its end.
- It counts in the minute in which it became known, not in the one in which it began.
- What arrives more than 2 minutes after its end counts nowhere. In the generated days that is about 1% of the spans. Flink does the same (`docs/streaming.md`), so that a model sees the same numbers in training and in use.
- Alerts of the generated days follow the same rule. They are computed from `known_at` and `known_failed` of `lake.silver.stg_calls`.

`test_later_data_changes_no_feature` makes records of which some come very late, computes the features once with everything and once with only what had arrived, and compares all rows up to that moment.

One thing does come from hindsight: which alerts form one incident. A later alert can join two incidents to one. The features of its suspects still use only alerts that were known at `moment`.

## `feat_service_window`

`EventStream` of `flagd` is no request here, as in all other tables: this call stays open for minutes and ends with an error.

The first 14 features exist three times, with the endings `_5m`, `_15m` and `_60m`. "The hour before" always ends where the window begins. A service has a row if anything at all was known about it in the last 2 hours. Databases have no spans of their own, so of the numbers about requests they only have `asked_error_ratio`.

| Feature | Formula | Unit | NULL means |
|---|---|---|---|
| `requests_per_min` | server spans / minutes of the window; those of the generator are divided by its scale | requests per minute | no request in the window nor in the hour before it |
| `requests_change` | requests per minute in the window / requests per minute in the hour before it | ratio, 1 = as before | fewer than 10 spans in the hour before |
| `error_ratio` | server spans with status error / server spans | share, 0 to 1 | no request in the window |
| `p95_ms` | 95th percentile (nearest rank) of the duration of server spans | ms | no request in the window |
| `p95_change` | p95 of the window / p95 of the hour before it | ratio, 1 = as before | no request in the window or in the hour before |
| `out_error_ratio` | client spans of the service with status error / its client spans | share, 0 to 1 | it called nobody in the window |
| `asked_error_ratio` | client spans of others with status error that name this service / all that name it | share, 0 to 1 | nobody called it in the window |
| `error_logs_per_min` | log records of level error or fatal / minutes of the window; those of the generator are divided by its scale | records per minute | no log in the window nor in the hour before it |
| `new_templates` | templates of log messages that this service never wrote before the window | templates | it has no logs, or the first is less than a day old, so that everything would be new |
| `pods_unready` | highest number of pods that were missing or not ready | pods | no metrics in the window |
| `restarts` | container restarts in the window | restarts | no metrics in the window |
| `cpu_cores` | average use of CPU | cores | no metrics in the window |
| `cpu_change` | average use in the window / average use in the hour before it | ratio, 1 = as before | no metrics in the window or in the hour before |
| `memory_share` | highest use of memory / its limit | share, 0 to 1 | no metrics in the window, or no limit |
| `in_trouble` | in the last 5 minutes at least 2 and more than 5% of the requests failed, by its own spans or by those of its callers, or a pod is not ready for the second minute | yes or no | never empty |
| `minutes_since_change` | time since the last deploy, config or scale of the service | minutes | no such change in the last 12 hours. A flag names no service, so it does not count |
| `trouble_after_change` | in_trouble became true within 10 minutes after that change | yes or no | no change in the last 12 hours |

## `feat_incident_candidate`

`moment` is two minutes after the first alert, when the commander of the agents starts, rounded up to the minute. Suspects are the services with an alert by then, those that called one of them in the hour before, and those that were called by one of them. `load-generator` is left out, because it is not a part of the shop. Every row also has all features of `feat_service_window` for its service at that moment.

| Feature | Formula | Unit | NULL means |
|---|---|---|---|
| `alerts` | alerts of this service in the incident | alerts | never empty |
| `critical_alerts` | those of them that are critical | alerts | never empty |
| `alert_rank` | 1 if no service of the incident had an alert earlier, 2 if one had, and so on | rank | it has no alert |
| `callers` | services that called it in the hour before moment | services | never empty |
| `callers_alerted` | those of them that have an alert in the incident | services | never empty |
| `callees` | services that it called in the hour before moment | services | never empty |
| `callees_alerted` | those of them that have an alert in the incident | services | never empty |

## Labels
`make labels` (`lakehouse/labels.py`) writes `truth.shop.incident_labels` again from the present suspects and faults. It joins the features on `incident_id` and `service`:

| Column | Meaning |
|---|---|
| `is_cause` | This suspect was broken |
| `injection_id`, `fault_type` | The fault that the incident belongs to: the latest one that was active when the incident opened, or had ended less than 6 minutes before |
| `changed` | A change of the shop caused the fault |
| `decoy` | Another service was changed shortly before, and has nothing to do with it |

- Trino writes the table as `admin`. Spark has no key for the truth, and the user `agents` gets "Access Denied"; a test on the cluster tries it.
- An incident without a fault has no labels.
- An incident can have labels and no cause. This is a second incident of the same fault, opened for its callers when the first one was over or half an hour old. For training, take only incidents with a cause.

## What Phase 3 has to know
From the 90 generated days (2026-09-21 to 12-19), printed by `make labels`:

| | |
|---|---|
| Faults | 270: 151 caused by a change, 119 not. 35 of these have a decoy |
| Faults with an incident | 224 (83%). In each of them the broken service is among the suspects |
| Faults never seen by an alert | All 27 `kafka_lag`, since no alert looks at the queue, and 19 of 27 `cpu_saturation`, all in services without a CPU limit |
| Incidents | 292, one of them without a fault. 274 have their cause among the suspects, 17 are second incidents |
| Suspects per incident | 6.4 on average, 2 to 13 |

How much the two extra features give away:

| The features show | Broken service | Other suspects |
|---|---|---|
| A change in the hour before | 144 of 274 (53%) | 25 of 1585 (1.6%) |
| A change, and trouble soon after it | 94 of 274 (34%) | 1 of 1585 |
| A new log template in 15 minutes | 47 of 274 (17%) | 21 of 1585 (1.3%) |

- **A change gives a lot away.** If a suspect was just changed, it is the cause in 144 of 169 cases. There are too few harmless changes among the suspects: only 16 of the 38 incidents with a decoy have the changed service among them. So the ranker must also be measured without the features about changes, and separately for faults with and without a change.
- `trouble_after_change` is almost always right when it is set, because harmless changes of the generator never come with trouble. Do not expect that of the real shop.
- A new template becomes rare with time: each fault writes the same messages again, and only the first one is new.
- The incidents of the evals (22 to 25 December) have no features, since telemetry is only kept since 28 December.
