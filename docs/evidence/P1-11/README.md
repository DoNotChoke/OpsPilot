# Evidence P1-11 Results of the MVP

The eval of 2026-12-25 (`evals/reports/20261225T035505Z/`, which is not in git). Discussion: `docs/results-mvp.md`.

| File | Content |
|---|---|
| `report.md`, `report.json` | Summary, comparison with the baseline and one line per run, written by `evals/report.py` |
| `runs/<scenario>-<number>.json` | What the harness saw in a run: truth, report and proposal of the agents, decision, times, tokens, anomaly scores |

## Why `action-mcp` refused proposals
From its event log, during each run. Digits are left out of the texts.

| Run | Refused | Reasons |
|---|---|---|
| S01-1 | 7 | 2 × `escalate` is no known kind, 2 × nothing would change, no older version, a flag without a name, an unknown flag |
| S01-2 | 1 | `escalate` is no known kind |
| S03-1 | 1 | No older version |
| S04-1 | 10 | The service `shop` does not exist |
| S04-2 | 59 | The service `shop` does not exist |
| S05-1, S05-2 | 1 each | Revision 1 is not there; the second try was right |
| S09-1, S09-2, S10-1, S10-2 | 2 each | `escalate` is no known kind, then no older version |
| all others | 0 | |

`escalate` was the first call in all six runs of S01, S09 and S10.

## Demo
Still open: the steps of `docs/demo.md` on a cluster made from nothing.
