# qwen-cli.docker

Internal Qwen / Bailian gateway. One container, two jobs, served only on the
docker `nginxNet` network (no published host port); serverhome nginx exposes it
to loopback/LAN/tailnet as `/qwen-cli/`.

1. **Quota bridge** for LiteLLM's `/quota/qwen` pass-through and the balance
   service: Token Plan and PAYG free-tier readings for any number of accounts
   declared in [`accounts.json`](accounts.json).
2. **`bl` CLI gateway** for agents: profile listing, a read-only allow-listed
   command runner, and the locally installed Bailian skill docs.

## Accounts

`accounts.json` is mounted read-only and contains no secrets:

| field | meaning |
|---|---|
| `name` | API account id (used by `?account=<name>` and `/bl/exec`) |
| `label` | human label |
| `profile` | `bl --config <profile>` profile in `~/.bailian/config.json` (optional) |
| `cookie` | `{file, console}`: cookie filename under `./cookies/` and console type (`qianwen` or `bailian`) (optional) |
| `tokenPlan` | include in Token Plan snapshots (default `true`) |
| `freeTier` | include in PAYG free-tier aggregation (default `false`) |

When an account has both a cookie and a CLI profile, both paths run in parallel
and the first valid answer wins. Add or remove accounts by editing
`accounts.json` and dropping cookie files into `./cookies/` (gitignored, mode
600), then `docker compose up -d` (no rebuild needed).

## API

No application auth: nginx's `/qwen-cli/` location only allows loopback,
private LAN and tailscale ranges.

| method | path | purpose |
|---|---|---|
| GET | `/healthz` | service, CLI availability, account/skill counts |
| GET | `/accounts` | configured accounts and capabilities |
| GET | `/quota/token-plan[?account=<name>][&refresh=1]` | Token Plan readings, all or one account |
| GET | `/quota/free[?account=<name>][&refresh=1]` | PAYG free-tier readings, all or one account |
| POST | `/quota/qwen[?refresh=1]` | aggregate `{accounts, free_accounts}` snapshot for LiteLLM / ai-balance-service |
| GET | `/bl/accounts` | `bl config list` profiles and active profile |
| POST | `/bl/exec` | run an allow-listed read-only `bl` command |
| GET | `/skills` | installed Bailian skills (name/description/version) |
| GET | `/skills/<name>` | `SKILL.md` content plus file list |
| GET | `/skills/<name>/files/<path>` | bundled skill file |

`/bl/exec` body: `{"account": "<account-or-profile>", "args": ["usage",
"token-plan", "--output", "json"], "timeout": 30}`. Account switching injects
`--config <profile>` per request (stateless). The allow-list currently covers
`config list`, `auth status`, read-only `usage` queries, `benefit free-tier`
(query only), and `skill list|get|search`; write/settings/generation commands
stay closed for now.

Caches: the Token Plan snapshot (default 10s) and free-tier snapshot (default
120s) are single-flight with stale-while-revalidate, so bursts never stack
duplicate CLI runs.

## Deploy (serverhome)

```sh
# cookie files (not in git)
install -d -m 700 cookies
install -m 600 /path/to/qwen-console-cookie cookies/qwen-console-cookie
install -m 600 /path/to/qwen-console-cookie-mintgreen cookies/qwen-console-cookie-mintgreen

docker compose up -d --build
docker exec nginx nginx -t && docker exec nginx nginx -s reload
curl -s http://serverhome.tail2e6efb.ts.net:8081/qwen-cli/healthz
```

LiteLLM pass-through target: `http://serverhome.tail2e6efb.ts.net:8081/qwen-cli/quota/qwen`.
The `bl` binary is mounted from `~/.local/share/bailian-cli` at the same absolute path (read-only, so the `current` symlink resolves) and the
CLI OAuth/skills directory from `~/.bailian` (read-write).
