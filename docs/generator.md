# Generator of history

Phase 3 learns from weeks of telemetry, but the shop has run for only a few days. The generator makes 90 days, 2026-09-21 to 2026-12-19, that look like the healthy shop. They end before the first real fault, so made and real days never overlap.

```bash
make generate DAYS=90                      # into the bucket landing (profile data), then a comparison
make generate DAYS=1 FIRST=2026-10-05      # any day alone, without the days before it
uv run python -m generator run --out /tmp/x    # into a folder, without a cluster
uv run python -m generator measure         # learn again from the last hour of the shop (Kafka)
```

## How it works
1. **Measure once.** `measure` reads one hour from Kafka and writes `generator/profile.json.gz`. Per kind of request (16, for example `user_browse_product`) it keeps how often it comes and up to 250 example traces with their logs. Per container it keeps the distribution of CPU and memory.
2. **Make.** For each hour, requests arrive at random moments at the measured rate. Each takes one example, gets new ids, and runs a few percent faster or slower (`jitter`).

Whole traces are kept, and not a latency per service, because services depend on each other: if `payment` is slow, `checkout` is slow in the same trace.

| File | Job |
|---|---|
| `generator/config.yaml` | Seed, days, daily and weekly rhythm, sizes |
| `generator/profile.py` | From messages to the profile; picks the examples whose latencies fit best |
| `generator/telemetry.py` | From the profile to the lines of one hour |
| `generator/days.py` | Runs hours side by side, stores them, compares them with the shop |
| `generator/kafka.py`, `storage.py` | Reads Kafka; writes to the bucket or a folder |

## Output
`<topic>/day=YYYY-MM-DD/hour=HH.jsonl.gz` for `otel.spans`, `otel.logs` and `otel.metrics`. A line is what a Kafka message would hold (ADR 0007): one trace, the logs of one service and minute, or the metrics of one container at one moment. All fit the contracts in `contracts/topics/`.

The random numbers of an hour depend only on seed, date and hour. So the same settings give the same bytes, in any order and with any number of processes.

A request belongs to the hour in which it starts. Its last spans can lie a little after the hour, also after midnight. Jobs must go by the time in the record, not by the name of the file.

## Traffic
The shop writes about 140 GB in 90 days, 14 times what this machine should hold. So `small` makes **10% of the requests** (`scale`), with the same latencies and the same shares between services. **A feature that counts requests must be divided by `scale`**, or the real shop looks overloaded to a model.

The shop has constant traffic, because a load generator makes it. The history has a rhythm instead: 40% more at 14:00 UTC, 40% less at 02:00, and 30% less on weekends. It is our own assumption. CPU follows it, latency does not.

## Different from the shop
- No events inside spans, and of the metrics only those that jobs use: CPU, memory, memory limit, restarts, readiness, and replicas. Request metrics come from the spans.
- One trace is one line. The collector often splits a trace over several messages.
- A metric is drawn anew each time, so memory does not grow slowly as in a real process.
- `change-publisher` is left out. It belongs to OpsPilot, not to the shop.
- p99 of a service with few calls moves a lot between days, in the shop too: for `quote` it was 0.7 ms in one half hour and 1.7 ms in the next. Compare at least a week.
- `large` (~100 GB and more) is only for EKS.
- Faults, dirty data, Kubernetes events and changes come with T42.
