# Evidence P1-10 Eval harness

## One scenario first
`make eval SCENARIOS=S06 RUNS=1`, 2026-12-25 03:48 UTC. The fault was found and repaired, but the action was scored as wrong: the harness had built the proposal without its `dry_run_diff`, so it broke the contract. Fixed with a test before the full run.

## Full run
`make eval SCENARIOS=S01..S10 RUNS=2`, 2026-12-25, 03:55 to 08:13 UTC, without any manual step on the shop or the agents. Runs take 6 to 20 minutes, 13 on average, including the wait until the shop is quiet again.

It was done in three parts on purpose, each with its own time limit, and so used the resume two times:
```
$ make eval SCENARIOS=S01..S10 RUNS=2 MINUTES=90
$ make eval RESUME=20261225T035505Z MINUTES=95
07:31:21 S07-2: completed
the time is up
continue with: make eval RESUME=20261225T035505Z
make: *** [eval] Error 3
$ make eval RESUME=20261225T035505Z MINUTES=95
...
08:13:50 S10-2: completed
```
Exit code 3 means that the time was up, 0 that all runs are scored.

**20 of 20 runs scored, 0 not scored, 1 incident per fault.** The report is in `docs/evidence/P1-11/`, the discussion in `docs/results-mvp.md`.

## Cool-down
The wait before a run ends only when all conditions hold. After S09 (`payment` unreachable):
```
08:04:27 S10-2 starts
  waiting: alerts were firing; 0 orders in 2 minutes, 0 failed
  waiting: alerts were firing
inj-0092: S10 is active for 3600s
```
After a rollout, which `rca-agent` would otherwise see as a recent change:
```
07:48:12 S09-2 starts
  waiting: the shop was changed at 2026-12-25T07:46:11Z; alerts were firing
  waiting: the shop was changed at 2026-12-25T07:46:11Z
```

## Failures
No run hung or crashed in this eval, so these paths are shown by `tests/test_eval_runner.py`, which plays the cluster, the clock and the agents: a run without an alert, a commander that crashes or never ends, a question instead of a proposal, a shop that does not recover, and a model that is away. In each case the fault is removed, the shop is restored and the next run starts.

After the eval all Deployments of the shop were available, and no fault was left.
