# Generator of history

Phase 3 learns from weeks of telemetry, but the shop has run for only a few days. The generator makes 90 days, 2026-09-21 to 2026-12-19, that look like the shop: mostly healthy, with 270 incidents, dirty data and one release that is slower for good. They end before the first real fault, so made and real days never overlap.

```bash
make generate DAYS=90                      # files, truth, and then a check (profile data)
make generate DAYS=1 FIRST=2026-10-05      # any day alone, without the days before it
uv run python -m generator run --out /tmp/x    # into a folder, without a cluster
uv run python -m generator measure         # learn again from the last hour of the shop (Kafka)
```

`make generate` runs three commands: `run` writes the files, `truth` replaces the generated records in `truth.shop.fault_injections`, and `check` reads the files again and reports rates and latencies.

## How it works
1. **Measure once.** `measure` reads one hour from Kafka and writes `generator/profile.json.gz`. Per kind of request (16, for example `user_browse_product`) it keeps how often it comes and up to 250 example traces with their logs. Per container it keeps the distribution of CPU and memory.
2. **Make.** For each hour, requests arrive at random moments at the measured rate. Each takes one example, gets new ids, and runs a few percent faster or slower (`jitter`).

Whole traces are kept, and not a latency per service, because services depend on each other: if `payment` is slow, `checkout` is slow in the same trace.

| File | Job |
|---|---|
| `generator/config.yaml` | Seed, days, daily and weekly rhythm, sizes |
| `generator/profile.py` | From messages to the profile; picks the examples whose latencies fit best |
| `generator/telemetry.py` | From the profile to the lines of one hour |
| `generator/incidents.py` | The plan: what breaks and what changes in all 90 days |
| `generator/traces.py` | Builds a trace again when one of its calls is slow or fails |
| `generator/events.py` | Lines of `k8s.events` and `change.events` |
| `generator/defects.py` | Makes the data dirty, and measures how dirty the files are |
| `generator/days.py` | Runs hours side by side, stores them, compares them with the shop |
| `generator/kafka.py`, `storage.py` | Reads Kafka; writes to the bucket or a folder |

## Output
`<topic>/day=YYYY-MM-DD/hour=HH.jsonl.gz` for `otel.spans`, `otel.logs`, `otel.metrics`, `k8s.events` and `change.events`. A line is what a Kafka message would hold (ADR 0007): one trace, the logs of one service and minute, the metrics of one container at one moment, or one event. All fit the contracts in `contracts/topics/`.

Two more files per hour:
- `otel.spans/day=.../hour=11.from-10.jsonl.gz`: spans of hour 10 that arrive in hour 11. The last one lies in the day after the history.
- `defects/day=.../hour=10.jsonl.gz`: how many defects were made in hour 10. Silver must remove exactly that many duplicates.

The random numbers of an hour depend only on seed, date and hour. So the same settings give the same bytes, in any order and with any number of processes.

A request belongs to the hour in which it starts. Its last spans can lie a little after the hour, also after midnight. Jobs must go by the time in the record, not by the name of the file.

## Incidents
Three a day, 10 to 40 minutes long, never two at once. Each of the ten fault types comes 27 times.

A fault acts on the calls of one service (`Incident.blow`). The trace around the call is then built again: who waits for it takes longer, who needs its answer fails too, and what a failed caller would have done next is missing. `email` and `flagd` are the exceptions; the shop goes on without them. So incidents follow the topology without a list of who suffers.

| Fault type | In traces | Elsewhere |
|---|---|---|
| `latency` | The caller waits 0.2 to 2 s longer; the service itself is as fast as before | |
| `error_rate` | 20 to 90% of the calls fail | Error logs |
| `crashloop`, `oom` | Calls are refused while the container is down | Restarts, readiness, `BackOff`; with `oom` the memory fills up |
| `cpu_saturation` | 2 to 12 times slower | CPU at its limit |
| `bad_deploy` | Half of them: calls fail. The others: nothing, the old pod goes on | Always a change; `Failed`, `BackOff`, a pod that is not ready |
| `dependency_down` | Calls end after 1 to 10 s without an answer | The pod looks healthy |
| `cache_failure` | Slower and slower | Memory grows |
| `kafka_lag` | `email` up to 4 times slower | `kafka.consumer_group.lag` grows |
| `dns_failure` | One service cannot reach one other | Error logs with the name |

**Changes.** Half of the faults come right after a change of the broken service, and end when it is taken back. A bad deploy always does. The others have no change, and a third of those have a harmless one elsewhere just before (a decoy). About four harmless changes a day come on top. So neither "something changed" nor "nothing changed" gives the answer.

**Truth** goes to `truth.shop.fault_injections`, next to the real faults: `injection_id` begins with `gen-`, `scenario_id` is `generated`, and `params` says how bad it was and whether there was a change or a decoy. Nothing in `landing` names an incident; a test looks for the words.

**The release.** On 2026-11-30 `product-catalog` 3.3.0 replaces 3.2.0 and needs 1.5 times as long from then on. That is no incident and has no truth record. It is the drift that `drift_monitor` must find in Phase 3.

## Defects
| Setting | What happens | Who must cope |
|---|---|---|
| `duplicate_spans` 1% | The same span comes again 1 to 30 s later, sometimes in the file of the next hour | Dedup in silver |
| `late_spans` 1% | A span comes 2 to 55 minutes after its trace | Watermarks, the dead-letter topic |
| `json_logs_from` 2026-11-05 | Text becomes `{"time","level","message","logger"}`, and the level leaves its own field. The access log of `frontend-proxy` stays as it is | The log parser |
| `hot_user` 20% | One user sends a fifth of all user requests | Skew in joins |
| `skewed_hours` 5% | The clock of one service is 0.5 to 5 s wrong for an hour, in spans and logs | Calls that begin before their caller |

`check` finds the defects without knowing how they were made, and compares three numbers: configured, made, found. It marks a rate with `!` if it is off by more than 10%, or if made and found differ at all.

## Traffic
All requests of the shop would be about 60 GB in 90 days (0.74 GB for one working day), and this machine should hold 10. So `small` makes **10% of the requests** (`scale`), with the same latencies and the same shares between services. **A feature that counts requests must be divided by `scale`**, or the real shop looks overloaded to a model. The tables of gold already are.

The shop has constant traffic, because a load generator makes it. The history has a rhythm instead: 40% more at 14:00 UTC, 40% less at 02:00, and 30% less on weekends. It is our own assumption. CPU follows it, latency does not.

## Different from the shop
- No events inside spans, and of the metrics only those that jobs use: CPU, memory, memory limit, restarts, readiness, and replicas. Request metrics come from the spans.
- One trace is one line. The collector often splits a trace over several messages.
- A metric is drawn anew each time, so memory does not grow slowly as in a real process.
- `change-publisher` is left out. It belongs to OpsPilot, not to the shop.
- p99 of a service with few calls moves a lot between days, in the shop too: for `quote` it was 0.7 ms in one half hour and 1.7 ms in the next. Compare at least a week.
- `large` holds all requests, about 60 GB, and is only for EKS. One day of it takes half a minute.
- `kafka_lag` is our own idea. The shop runs without its queue, so no scenario shows what it looks like. The metric exists only in the generated days.
- Restarts are counted on, also after a new pod came, and a new pod keeps its old name.
- Requests keep coming at the same rate during an incident. In the shop, users wait for an answer first.
- The profile is corrected for one thing: the clock of `quote` was 164 s behind when it was measured (docs/limitations.md, L9). Otherwise every generated hour would have a wrong clock.
