# Reach vLLM on the rented machine

vLLM listens on `127.0.0.1:8000` of that machine and nowhere else. Its API key protects paths such as `/v1`, but not `/pause`, `/update_weights` or `/invocations` ([vLLM security guide](https://github.com/vllm-project/vllm/blob/v0.35.0/docs/usage/security.md)). So never open the port itself, and let a tunnel pass only what is needed.

## SSH (default)
Every rented machine has SSH. No other service is involved, no domain is needed, and only this Mac can use the tunnel.

```bash
while true; do
  ssh -N -L 127.0.0.1:8001:127.0.0.1:8000 \
    -o ServerAliveInterval=15 -o ExitOnForwardFailure=yes <user>@<machine>
  sleep 3   # reconnects after a break, for example when the Mac slept
done
```

| From | `LLM_BASE_URL` |
|---|---|
| This Mac (`make llm-smoke`) | `http://localhost:8001/v1` |
| Pods in kind (the gateway) | `http://host.docker.internal:8001/v1` |

Checked on 2026-12-24 with OrbStack: a pod reaches a port that listens only on the Mac's `127.0.0.1` by that name.

## Cloudflare Tunnel (for a cluster that is not on this Mac)
Needed for the EKS day, when no Mac is in between. It needs a domain at Cloudflare, and creating the DNS record is up to a human (CLAUDE.md §6). Not tried yet.

`~/.cloudflared/config.yml` on the rented machine:
```yaml
tunnel: <tunnel id>
credentials-file: /root/.cloudflared/<tunnel id>.json
ingress:
  - hostname: <llm.your-domain>
    path: ^/v1/(models|chat/completions)$
    service: http://127.0.0.1:8000
  - service: http_status:404   # everything else, such as /pause
```

```bash
cloudflared tunnel login
cloudflared tunnel create opspilot-llm
cloudflared tunnel route dns opspilot-llm <llm.your-domain>   # changes DNS
cloudflared tunnel ingress rule https://<llm.your-domain>/pause   # must say http_status:404
cloudflared tunnel run opspilot-llm
```

Do not use a quick tunnel (`cloudflared tunnel --url ...`): it gives everybody with the address every path.
