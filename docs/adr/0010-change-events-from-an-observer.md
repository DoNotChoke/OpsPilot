# 0010 — Change events come from an observer, not from the injector

- **Status:** Accepted
- **Date:** 2026-12-25

## Context
ROADMAP P2-02 lets the injector and deploy scripts write to `change.events`. The injector knows the truth, and features built from its messages could carry it to the model. It also misses the changes that agents and people make.

`opsdata-mcp` already finds every change of the shop by comparing snapshots of its Deployments and flags (P1-04).

## Decision
A small publisher uses the same comparison and writes what it finds to `change.events`, keyed by the target. The injector writes nothing to Kafka.

## Consequences
- A change looks the same whether a fault, an agent or a person made it, as in a real company.
- Chaos Mesh faults leave no change event, because nothing in the shop was changed. That is right.
- An event comes up to 30 s after the change and carries the time of the write. If two changes happen between two looks, only the last state is seen.
- P5 can add notifications from ArgoCD as a second source.
