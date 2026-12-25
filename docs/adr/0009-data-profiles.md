# 0009 — Three data profiles instead of one

- **Status:** Accepted
- **Date:** 2026-12-25

## Context
PROJECT §9.1 lists one profile `data` with 12 GiB. The planned components need about 16.3 GiB of requests, on a VM with 15.7 GiB (`tasks/phase-2-plan.md`). Stream and batch jobs share Kafka and the lakehouse, but do not need each other at the same time.

## Decision
| Profile | Contains | Estimate |
|---|---|---|
| `data` | core + Kafka, SeaweedFS, Lakekeeper, Postgres, Trino | 8.0 GiB |
| `data-stream` | `data` + Flink, Debezium | 11.5 GiB |
| `data-batch` | `data` without the shop + Airflow, Spark, Marquez when needed | 10.9 GiB, 11.4 with Marquez |

- Each has the budget of 12 GiB. The table is an estimate until the components are installed.
- A profile can leave out components of the ones it includes (`without` in `infra/profiles.toml`). `data-batch` leaves out the shop: batch jobs read what is in Kafka and in files.
- `make up` refuses a profile that does not fit next to an enabled one, for example `data` next to `agent`, and names the command that makes room.
- The data profiles get a Postgres of their own. The one of `agent` stays as it is.

## Consequences
- Comparing batch and stream (P2-07) takes two steps: Flink writes, then the profile changes, then Spark reads the same hours.
- Agents and Kafka are never up together before the EKS day. Of the chaos scenarios, S05 to S08 work without profile `agent`, since they need no Chaos Mesh.
- `make up PROFILE=data-batch` removes the running shop; `make up PROFILE=data` brings it back.

## Alternatives considered
1. **Lower requests until everything fits:** the numbers would look right and the VM would still run out of memory.
2. **Switch off Loki, Tempo or Prometheus:** saves about 1 GiB, not enough, and the stream is compared with Prometheus.
