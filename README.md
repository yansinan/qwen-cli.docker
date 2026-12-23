# qwen-cli.docker

Internal Qwen / Bailian gateway on serverhome. One container, two jobs, served
only on the docker `nginxNet` network (no published host port); serverhome
nginx exposes it to loopback / LAN / tailnet as `/qwen-cli/`.

1. **Quota bridge** for LiteLLM's `/quota/qwen` pass-through and the balance
   service: Token Plan and PAYG free-tier readings for any number of accounts
   declared in [`accounts.json`](accounts.json).
2. **`bl` CLI gateway** for agents: profile listing, a read-only allow-listed
   command runner, and the locally installed Bailian skill docs.

Source of truth: this repository is a submodule of
[`yansinan/dockers`](https://github.com/yansinan/dockers) at
`/srv/dockers/qwen-cli.docker` on serverhome. Maintain it only there. Project
skill for agents: [`skills/qwen-cli/SKILL.md`](skills/qwen-cli/SKILL.md).

## Architecture

```
DSH balance plugin / any consumer
  → https://litellm.tail2e6efb.ts.net/quota
      external nginx (80/443, 60s cache on /quota and provider routes)
        → LiteLLM /quota pass-through (shared DB LiteLLM_Config.general_settings)
            → http://serverhome.tail2e6efb.ts.net:8081/_ai-balance/quota
                internal nginx 8081 (loopback/LAN/tailnet only, 60s cache)
                  upstream ai_balance_pool:
                    pi0wh:4120                      (primary)
                    ai-balance-service:4120         (serverhome backup, nginxNet)
                    → ai-balance-service (stateless) calls LiteLLM provider routes:
                        /balance/deepseek, /quota/minimax, /quota/stepfun,
                        /quota/qwen, /spend/gemini, ...
                        → LiteLLM pass-through /quota/qwen
                            → http://serverhome.tail2e6efb.ts.net:8081/qwen-cli/quota/qwen
                                nginx 8081 /qwen-cli/ → http://qwen-cli:4101/
                                    → qwen-cli container (this repo)
```

- `nginx` container runs on `nginxNet`; `qwen-cli` joins `nginxNet` as
  container name `qwen-cli` and publishes no host port.
- nginx route lives in
  `/srv/dockers/nginx.docker/conf.d/14-ai-balance-internal.conf` (`listen 8081`,
  allowlist 127.0.0.1 / 172.16.0.0/12 / 100.64.0.0/10 / 192.168.1.0/24):
  `location /qwen-cli/ { proxy_pass http://qwen-cli:4101/; }` (prefix stripped).
- LiteLLM pass-through `/quota/qwen` target is
  `http://serverhome.tail2e6efb.ts.net:8081/qwen-cli/quota/qwen` (configured in
  the shared DB row, applied through `POST /config/update`; do not use the
  container network name in the target because the same DB config is shared
  with Helix's LiteLLM). `/quota/qwen/sectoken` was removed.
- Public 80/443 nginx `/quota` and `/quota/qwen` cache locations are unchanged.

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

Current accounts:

| name | tokenPlan | freeTier | sources |
|---|---|---|---|
| `main` | yes | no | qianwen console cookie (`qwen-console-cookie`), profile `token-plan` |
| `mintgreen` | yes | yes | bailian console cookie (`qwen-console-cookie-mintgreen`), profile `qwen-mintgreen` |
| `qwen-payg` | no | yes | profile `qwen-payg` |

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
| GET | `/quota/token-plan[?account=<name>][&refresh=1]` | Token Plan readings, all or one account (`{accounts:[{account,status,remainingPercent,windows,source,error?}],fetchedAt}`) |
| GET | `/quota/free[?account=<name>][&refresh=1]` | PAYG free-tier readings, all or one account (`{accounts:[{account,status,remainingPercent,models,usableModels,totalTokens,reason?}],fetchedAt}`) |
| POST | `/quota/qwen[?refresh=1]` | aggregate `{accounts, free_accounts, fetchedAt}` snapshot for LiteLLM / ai-balance-service |
| GET | `/bl/accounts` | `bl config list` profiles and active profile |
| POST | `/bl/exec` | run an allow-listed read-only `bl` command |
| GET | `/skills` | installed Bailian skills (name/description/version) |
| GET | `/skills/<name>` | `SKILL.md` content plus file list |
| GET | `/skills/<name>/files/<path>` | bundled skill file |

`/bl/exec` body: `{"account": "<account-or-profile>", "args": ["usage",
"token-plan", "--output", "json"], "timeout": 30}`. Account switching injects
`--config <profile>` per request (stateless); omitting `account` uses the CLI's
active profile. The allow-list currently covers `config list`, `auth status`,
read-only `usage` queries (`token-plan`, `coding-plan`, `summary`, `stats`,
`models`, `overview`, `trend`, `dimensions`, `breakdown`), `benefit free-tier`
(query only) and `skill list|get|search`; writes/settings/generation commands
stay closed for now.

Caches: the Token Plan snapshot (default 10s) and free-tier snapshot (default
120s) are single-flight with stale-while-revalidate, so bursts never stack
duplicate CLI runs. `bl` itself runs one subprocess at a time (a global lock):
concurrent OAuth refreshes of the shared `~/.bailian/config.json` can leave the
CLI reporting "the previous OAuth refresh did not finish safely".

The free-tier query uses `bl benefit free-tier --model-type text --all --output
json --quiet` (the old `bl usage free` is deprecated in bl 2.25); the JSON is a
`{items:[...]}` object, and a leading warning object may appear on stdout —
parsers must skip warning objects.

## Credentials and host mounts

| host path | container path | mode |
|---|---|---|
| `./accounts.json` | `/config/accounts.json` | ro |
| `./cookies/` (gitignored, 600) | `/run/qwen-cli/cookies/` | ro |
| `/home/dr/.bailian` | `/home/bridge/.bailian` | rw (OAuth refresh + skills) |
| `/home/dr/.local/share/bailian-cli` | same absolute path | ro (`current/bl` is v2.25.0) |

- `cookies/qwen-console-cookie` = key 0 / Qianwen platform console cookie;
  `cookies/qwen-console-cookie-mintgreen` = Mintgreen / Bailian console cookie.
  They were migrated from x1tablet on 2026-12-24 and are now maintained only
  here (or inside this repo's `cookies/` dir).
- `~/.bailian` was copied from x1tablet's working OAuth state on 2026-12-24;
  the previous serverhome copy is backed up at
  `/home/dr/.bailian.bak-20261224-010617`. x1tablet no longer runs qwen-cli and
  does not refresh this OAuth state.
- The `bl` binary is mounted at the same absolute path so the host `current`
  symlink resolves; update it on the host with `bl update` (inside-container
  auto-update cannot write the read-only mount and only warns).

## Deploy (serverhome)

```sh
cd /srv/dockers/qwen-cli.docker
# cookie files (not in git): cookies/qwen-console-cookie{,-mintgreen}, mode 600
docker compose up -d --build
curl -s http://serverhome.tail2e6efb.ts.net:8081/qwen-cli/healthz
docker exec qwen-cli python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:4101/quota/free', timeout=20).read()[:200])"
```

Nginx changes: edit `/srv/dockers/nginx.docker/conf.d/...`, then
`docker exec nginx nginx -t && docker exec nginx nginx -s reload`.

LiteLLM pass-through update (no restart needed; periodic DB reload applies it):

```sh
# read/update general_settings.pass_through_endpoints via POST /config/update
# with the LiteLLM master key; /quota/qwen -> http://serverhome.tail2e6efb.ts.net:8081/qwen-cli/quota/qwen
```

## Verify

```sh
curl -s http://serverhome.tail2e6efb.ts.net:8081/qwen-cli/healthz
curl -s 'http://serverhome.tail2e6efb.ts.net:8081/qwen-cli/quota/token-plan?account=mintgreen'
curl -s -X POST -H 'content-type: application/json' -d '{}' \
  http://serverhome.tail2e6efb.ts.net:8081/qwen-cli/quota/qwen
curl -s -X POST -H 'content-type: application/json' \
  -d '{"args":["config","list","--output","json"]}' \
  http://serverhome.tail2e6efb.ts.net:8081/qwen-cli/bl/exec
# end to end: all providers ok, qwen from mintgreen, free weighted across qwen-payg + mintgreen
curl -s https://litellm.tail2e6efb.ts.net/quota
```

## Related repositories

- [`ai-balance-service.docker`](https://github.com/yansinan/ai-balance-service.docker)
  — stateless provider aggregator; `qwen` provider reads `accounts[]` and `free`
  reads `free_accounts[]` from this service via LiteLLM's `/quota/qwen`.
  pi0wh is primary (host 4120), serverhome is backup (`ai-balance-service:4120`
  on `nginxNet`). Keep both repos in sync when the snapshot schema changes.
- [`dsh-balance`](https://github.com/yansinan/dsh-balance) — DSH Web UI plugin,
  consumes `/quota`. Its x1tablet DSH profile links to
  `/home/dr/workspace/dsh-balance` (the directory must stay in place on
  x1tablet even though its old `gateway/` bridge was removed).
- [`nginx.docker`](https://github.com/yansinan/nginx.docker) — `/qwen-cli/`
  route and `ai_balance_pool` on serverhome.
