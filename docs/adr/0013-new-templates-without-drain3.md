# 0013 — New log templates without Drain3, and SQL windows in the new Flink jobs

- **Status:** Accepted (by the user, 2026-12-30)
- **Date:** 2026-12-30

## Context
PROJECT.md names Drain3 for the job `log_templates`. The plan of Phase 2 wanted it only to say whether a template is new, next to our own `template_id`, which is the hash of a message without its variable parts (`services/common/templates.py`). `opsdata-mcp` and Spark already use that one. T50 also needs Flink and Spark to report the same new templates.

Drain3 learns from what it has read so far. Its groups depend on the order of the logs, so a second run, or Spark next to Flink, can get others. And its state is one object per service, which would have to be stored whole with each new log.

`red_metrics` also taught us that PyFlink loses timers around a crash (L19), and that a Python process per job is what costs memory.

## Decision
- **A template is new if its service never wrote its `template_id` before.** Drain3 is not used. For a day after the first log of a service nothing is called new, since everything would be.
- **In `log_templates` and `change_cep`, Python only reads messages and applies rules; Flink SQL counts.** Windows of a minute (`TUMBLE`) need no timers of ours. Python then gets one row per minute instead of one per log, and keeps what it needs in state without timers.
- **`change_cep` uses `MATCH_RECOGNIZE` on a stream of two events:** a change, and the beginning of trouble. What trouble is, is decided before that with the same definition as in Spark. So the pattern itself is only "a change, then trouble within 10 minutes".

## Consequences
- Flink and Spark agree on each template, also after a restart.
- A variable part that `template_id` does not know, such as a plain word, makes each message its own template. Then a rule has to be added there, for all users of it at once. In a day of the shop there were 33 and 17 new templates.
- If the SQL of a job changes, its state may not fit any more. Then the job starts without state (`docs/streaming.md`).

## Alternatives considered
1. **Drain3 in Flink and in Spark:** the order of the logs would have to be the same in both.
2. **Only SQL, without Python:** the attributes in OTLP and the contract are hard to check in SQL, and `template_id` would exist twice.
