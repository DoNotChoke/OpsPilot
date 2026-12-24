# DNS failure

A service cannot turn the name of another service into an address.

## Symptoms
- Logs contain `no such host`, `name resolution`, `getaddrinfo`, `NXDOMAIN` or `server misbehaving`.
- Calls fail at once and never reach the other service, which is healthy.
- Often only one name or one caller is affected.

## Check
- `search_logs` in the caller for the messages above, and which name they mention.
- `get_recent_changes`: a changed address in the settings of the caller means a wrong name, not a DNS fault.
- Do other services fail to resolve names as well? Then the DNS server of the cluster is affected.

## Fix
- A wrong name after a change: `rollback` of the caller.
- Otherwise no allowed action helps. Escalate to the platform team with the name and the message.

## Verify
- The messages stop and calls to the other service succeed.
