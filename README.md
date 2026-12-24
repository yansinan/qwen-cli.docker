# qwen-cli.docker

Internal Qwen / Bailian / Aliyun gateway on serverhome. One container, three
jobs, served only on the docker `nginxNet` network (no published host port);
serverhome nginx exposes it to loopback / LAN / tailnet as `/qwen-cli/` and
`/aliyun/`.

1. **Quota bridge** for LiteLLM's `/quota/qwen` pass-through and the balance
   service: Token Plan and PAYG free-tier readings for any number of accounts
   declared in [`accounts.json`](accounts.json).
2. **`bl` CLI gateway** for agents: profile listing, a read-only allow-listed
   command runner, and the locally installed Bailian skill docs.
3. **Aliyun CLI / MCP gateway**: the static Alibaba Cloud CLI binary and its
   OAuth profile live in this repo, and the container runs
   `aliyun utils mcp-proxy` on 8088 exposed as `/aliyun/`.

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
                                    → qwen_cli.py in qwen-cli container (this repo)

LiteLLM MCP server (aliyun_ecs / aliyun_oss, tools from Alibaba Cloud OpenAPI)
  → http://serverhome.tail2e6efb.ts.net:8081/aliyun/accounts/.../mcp
      nginx 8081 /aliyun/ → http://qwen-cli:8088/
          → aliyun utils mcp-proxy in the same qwen-cli container
```

- `nginx` container runs on `nginxNet`; `qwen-cli` joins `nginxNet` as
  container name `qwen-cli` and publishes no host port. Inside it,
  `entrypoint.sh` runs `qwen_cli.py` on 4101 and `aliyun utils mcp-proxy` on
  8088; if either exits the container stops and Docker restarts both.
- nginx route lives in
  `/srv/dockers/nginx.docker/conf.d/14-ai-balance-internal.conf` (`listen 8081`,
  allowlist 127.0.0.1 / 172.16.0.0/12 / 100.64.0.0/10 / 192.168.1.0/24):
  `location /qwen-cli/ { proxy_pass http://qwen-cli:4101/; }` (prefix stripped).
- LiteLLM pass-through `/quota/qwen` target is
  `http://serverhome.tail2e6efb.ts.net:8081/qwen-cli/quota/qwen` (configured in
  the shared DB row, applied through `POST /config/update`; do not use the
  container network name in the target because the same DB config is shared
  with Helix's LiteLLM). `/quota/qwen/sectoken` was removed.
- nginx route `/aliyun/` → `http://qwen-cli:8088/` (prefix stripped) exposes
  the Aliyun MCP proxy; exact `/aliyun` redirects to `/aliyun/`. The old
  `/aliyun-mcp/` route and the separate `aliyun-cli.docker` container/repo were
  removed on 2026-12-24.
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
| `zcore` | yes | yes | bailian console cookie (`qwen-console-cookie-zcore`), OAuth profile `qwen-zcore` |

Free-tier rows with zero Text models (e.g. zcore, which has only Vision free quotas) are
kept in the snapshot as `status: ok`, `models: 0`, `remainingPercent: 100` so the account
stays visible to aggregators; `ai-balance-service` excludes model-less accounts from the
weighted average.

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

## Credentials and mounts

All credentials now live in this repo directory (gitignored); the host keeps
compatibility symlinks (`/home/dr/.bailian`, `/home/dr/.aliyun`,
`/home/dr/.local/bin/aliyun` → repo paths), so host `bl`/`aliyun` continue to
work against the same files.

| repo path / host path | container path | mode |
|---|---|---|
| `./accounts.json` | `/config/accounts.json` | ro |
| `./cookies/` (gitignored, 600) | `/run/qwen-cli/cookies/` | ro |
| `./.bailian/` (gitignored) | `/home/bridge/.bailian` | rw (Bailian OAuth refresh + skills) |
| `./.aliyun/` (gitignored, 600 config) | `/home/bridge/.aliyun` | rw (Aliyun OAuth refresh + telemetry cache) |
| `./bin/aliyun` (gitignored, 104 MB static Go 3.7.0) | `/usr/local/bin/aliyun` | ro |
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
- `./.bailian` replaced host `/home/dr/.bailian`; `./.aliyun` replaced host
  `/home/dr/.aliyun`; `./bin/aliyun` replaced host `/home/dr/.local/bin/aliyun`.
  All three host paths are symlinks to the repo copies after the 2026-12-24
  consolidation. `.dockerignore` keeps them out of the build context.

## Aliyun CLI / MCP

- Binary: Alibaba Cloud CLI **3.7.0** (`./bin/aliyun`, static x86-64 Go,
  ~104 MB, no runtime libs). It is bind-mounted at `/usr/local/bin/aliyun`.
- Auth: OAuth profile `default` in `./.aliyun/config.json` (mode OAuth, CN,
  region `cn-hangzhou`, account root identity `1485550548588583`), created
  2026-12-24 via `aliyun configure --mode OAuth`; profile is 0600 and refreshed
  by the CLI automatically into the mounted `.aliyun/` dir.
- Process: `entrypoint.sh` starts
  `aliyun utils mcp-proxy --region-type CN --port 8088 --host 0.0.0.0 --no-browser --skip-mcp-oauth true`
  next to `qwen_cli.py`. `--skip-mcp-oauth true` exchanges the OAuth profile's
  STS token for an MCP token without a second browser flow. MCP proxy memory
  measured ~22–25 MiB RSS (idle host probe ~44 MB).
- MCP proxy lists 20 Alibaba Cloud OpenAPI MCP servers (410 tools total;
  `cms` alone has 291). Paths look like
  `/accounts/1485550548588583/system/<Product>/<server>/id/<id>/mcp` and are
  stable across restarts.
- LiteLLM registration (trimmed to actual usage): **only `aliyun_ecs`**
  (5 read-only tools: DescribeInstances/InstanceStatus/Regions/
  SecurityGroupAttribute/Zones) and **`aliyun_oss`** (10 read-only tools:
  ListBuckets/ListObjectsV2/GetBucketStat/GetBucketInfo/ACL/policy etc), both
  `allow_all_keys: true`, `auth_type: none`, active. URLs are
  `http://serverhome.tail2e6efb.ts.net:8081/aliyun/accounts/1485550548588583/.../mcp`.
  The earlier 9-server core set and all other product MCP servers are not
  registered; add one with `POST /v1/mcp/server` using a path from
  `docker logs qwen-cli`.
- There is no dedicated domain/DNS/CDN/traffic MCP server among the 20; call the
  `aliyun` CLI inside the container (or via host symlink) for those APIs.
- CLI usage: `docker exec qwen-cli aliyun version`, `docker exec qwen-cli aliyun
  configure list`, `docker exec qwen-cli aliyun ecs DescribeRegions --region
  cn-hangzhou`. The host `/home/dr/.local/bin/aliyun` symlink still works.
- DSH side: x1tablet `litellm-mcp-sync.timer` syncs all active LiteLLM MCP
  servers daily at 02:15 (restarting dsh-web if rows change); only
  `aliyun_ecs` / `aliyun_oss` appear there.

## Deploy (serverhome)

```sh
cd /srv/dockers/qwen-cli.docker
# secrets (not in git): cookies/qwen-console-cookie{,-mintgreen} (600),
# .bailian/ (Bailian OAuth+skills), .aliyun/ (Aliyun OAuth config.json 600),
# bin/aliyun (static CLI binary)
docker compose up -d --build
curl -s http://serverhome.tail2e6efb.ts.net:8081/qwen-cli/healthz
docker exec qwen-cli python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:4101/quota/free', timeout=20).read()[:200])"
docker exec qwen-cli aliyun configure list
docker logs qwen-cli --tail 20   # MCP Proxy Server Started + 20 Aliyun servers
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
curl -s http://serverhome.tail2e6efb.ts.net:8081/qwen-cli/skills | head -c 300
# Aliyun MCP via nginx (initialize) — use a path printed by docker logs qwen-cli:
curl -s -X POST -H 'content-type: application/json' \
  -H 'Accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"probe","version":"1"}}}' \
  'http://serverhome.tail2e6efb.ts.net:8081/aliyun/accounts/1485550548588583/system/Ecs/ecs-basic/id/pzyrO4EhBvw3XGkT/mcp'
# LiteLLM registered MCP servers (aliyun_ecs / aliyun_oss) through /hermes/mcp/<server_id>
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
- [`nginx.docker`](https://github.com/yansinan/nginx.docker) — `/qwen-cli/`,
  `/aliyun/` routes and `ai_balance_pool` on serverhome.
- The former `aliyun-cli.docker` repo/container was deleted on 2026-12-24; its
  binary, OAuth config and MCP proxy are now part of this repo/container. Its
  skill lives at [`skills/aliyun-cli/SKILL.md`](skills/aliyun-cli/SKILL.md).
