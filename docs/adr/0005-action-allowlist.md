# 0005 — What action-mcp may change

- **Status:** Accepted
- **Date:** 2026-12-24

## Context
`action-mcp` is the only way for agents to change the cluster. PROJECT §6.2 names four kinds of action and forbids delete, exec and other namespaces. It leaves open which objects and values are allowed. Small models make mistakes and can be misled by log text, so the limits must hold for any input.

## Decision
The allowlist is typed code in `services/action_mcp/allowlist.py`. Whatever it does not name is refused.

| Kind | Target | Limits | Risk |
|---|---|---|---|
| `rollback` | One of 13 Deployments in `shop` | An older revision that still exists. Default: the newest one with a different pod template, not counting restarts | medium |
| `scale` | Same | 1 to 5 replicas | low up, medium down |
| `restart` | Same | None | low |
| `toggle_flag` | ConfigMap `flagd-config` | Existing flags, only to `off` | low |

- **Not a target:** `astronomy-db` and `valkey-cart` keep their data in the pod, so a restart loses it. `flagd` and `load-generator` are not services of the shop. For these an agent can only escalate.
- **Flags only go off.** Every flag in the demo is a fault switch, so any other value would cause an incident.
- **One request shape.** An action becomes a JSON patch on a fixed path. The code has no other verb, and the patch touches only the replicas, the pod template or the flag file.
- **The proposal keeps the patch** that was dry-run, with a test that the object has not changed since. What is approved is then exactly what is applied.
- **Kubernetes enforces it again.** The Role names the same 13 Deployments and the ConfigMap, with `get` and `patch`. Listing ReplicaSets is added, because they hold the older revisions.
- **Proposals live 15 minutes** in the shared Postgres, by the clock of the database, so a restart of the server does not lose or extend them.

## Consequences
- A new service of the shop must be added to the code and to the chart; a test compares the two.
- A dry run needs the `patch` permission, so the ServiceAccount could change these objects. That it does not is up to the code; approval guards the apply tool.
- Kubernetes cannot limit a patch to some fields. The property tests cover that part.
- Argo Rollouts are not included until the project uses them.

## Alternatives considered
- **A list of forbidden targets:** a new object would be allowed until someone notices.
- **Separate ServiceAccounts for propose and apply:** cleaner, but a dry run needs the same permission, so nothing is gained.
- **Building the patch again when applying:** it could differ from what was approved.
