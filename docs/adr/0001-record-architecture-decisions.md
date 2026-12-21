# 0001 — Record architecture decisions with ADRs

- **Status:** Accepted
- **Date:** 2026-12-21

## Context
`PROJECT.md` is the source of truth for the design. During the work, some decisions will deviate from the design or choose among several options (technology, contracts, how to run locally vs. on EKS). Without a record, people or agents who come later won't know why the code is the way it is.

## Decision
- Each architecture decision is recorded as a file `docs/adr/NNNN-<slug>.md`, numbered sequentially; numbers are never reused.
- Short format: **Status · Date · Context · Decision · Consequences · Alternatives considered**.
- An ADR is required when: changing technology, changing a contract (tool, schema, topic), changing the `action-mcp` allowlist, or changing a version midway (`versions.md`).
- Write the ADR **before coding**. When an ADR is replaced, change its status to `Superseded by NNNN`; don't delete it.

## Consequences
- Every PR that changes the architecture must include an ADR. Reviewers read the ADR first, then the diff.
- If `PROJECT.md` and the code diverge, the ADR is where the reason is explained.
