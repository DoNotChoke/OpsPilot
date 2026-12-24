# Bad deploy

A new version does not start, or starts and behaves worse than the one before.

## Symptoms
- A new pod stays in `ImagePullBackOff` or `ErrImagePull`: the image tag is wrong or does not exist.
- The rollout does not finish. The old pods may still serve every request, so errors and latency can look normal.
- Or: errors, latency or restarts begin within minutes of a release.

## Check
- `get_recent_changes`: was the image or the configuration of the service changed shortly before?
- `get_service_health`: `unready_pods` above 0 without errors points to a version that cannot start.
- `search_logs`: messages that only the new version writes.

## Fix
- `rollback` to the version before. Read the image in the dry-run diff: the version before must be one that worked.
- A restart does not help, because it starts the same version again.

## Verify
- The rollout is finished and no pod is unready.
