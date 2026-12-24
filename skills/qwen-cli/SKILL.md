---
name: qwen-cli
description: Operate or extend qwen-cli.docker — the internal Qwen/Bailian quota bridge and bl CLI gateway (multi-account, skills API, read-only exec API).
version: 1.0.0
author: yansinan
license: MIT
metadata:
  hermes:
    tags: [qwen, bailian, bl, quota, balance, litellm, nginx, tailscale, qwen-cli]
    related_skills: [ai-balance-service, litellm-gateway-ops]
---

# qwen-cli.docker 项目技能

独立仓库：[`yansinan/qwen-cli.docker`](https://github.com/yansinan/qwen-cli.docker)，位于 serverhome `/srv/dockers/qwen-cli.docker`（`yansinan/dockers` 的子模块）。一个容器三用：Qwen Token Plan / PAYG free-tier 多账号配额桥接 + `bl` CLI 网关（只读命令、skill 文档）+ Aliyun CLI/MCP 网关。**以后只在 serverhome 维护并推远端**；x1tablet 上的旧桥与 `gateway/` 已删除；原独立的 `aliyun-cli.docker` 仓库/容器已于 2026-12-24 合并进本仓库并删除。

## 架构（当前生效）

```
DSH 插件 / 任意消费端
  → https://litellm.tail2e6efb.ts.net/quota
      serverhome 外部 nginx（80/443，/quota 与各 provider 路由 60s 缓存）
        → LiteLLM /quota pass-through（DB LiteLLM_Config.general_settings）
            → http://serverhome.tail2e6efb.ts.net:8081/_ai-balance/quota
                serverhome nginx 内部 8081（allow 127/172.16/100.64/192.168.1；cache 60s）
                  ai_balance_pool：pi0wh:4120（主）→ ai-balance-service:4120（serverhome 备，nginxNet）
                  → ai-balance-service 调 LiteLLM 各 provider 路由
                      → /quota/qwen（LiteLLM pass-through）
                          → http://serverhome.tail2e6efb.ts.net:8081/qwen-cli/quota/qwen
                              → nginx 8081 `/qwen-cli/`（去前缀）→ http://qwen-cli:4101/
                                  → qwen_cli.py（qwen-cli 容器内）

LiteLLM MCP（aliyun_ecs / aliyun_oss，只读 ECS/OSS OpenAPI）
  → http://serverhome.tail2e6efb.ts.net:8081/aliyun/accounts/.../mcp
      nginx 8081 `/aliyun/` → http://qwen-cli:8088/
          → aliyun utils mcp-proxy（同一个 qwen-cli 容器内，entrypoint.sh 启动）
```

- 容器：`qwen-cli`（`docker-compose.yml` 构建 `qwen-cli:local`，`python:3.13-slim`），只加入 `nginxNet`，**不发布任何 host 端口**。`entrypoint.sh` 同时启动 qwen_cli.py（4101）和 `aliyun utils mcp-proxy`（8088）；任一进程退出容器即退出并由 Docker 重启两者。`server_version = qwen-cli/1.0`。
- nginx 路由：`/srv/dockers/nginx.docker/conf.d/14-ai-balance-internal.conf` 的 8081 server 内 `location /qwen-cli/ { proxy_pass http://qwen-cli:4101/; }`，`location = /qwen-cli` 302 到 `/qwen-cli/healthz`；另有 `location /aliyun/ { proxy_pass http://qwen-cli:8088/; }`（MCP）以及 `location = /aliyun` 302 到 `/aliyun/`。旧的 `/aliyun-mcp/` 已移除。仅内网 + tailscale + 127.0.0.1 可访问，无应用层鉴权。
- LiteLLM pass-through（DB `LiteLLM_Config.general_settings.pass_through_endpoints`，serverhome/Helix 共享）：
  - `/quota/qwen` → `http://serverhome.tail2e6efb.ts.net:8081/qwen-cli/quota/qwen`，timeout 30（用 Admin API `POST /config/update` 更新，走 30s 周期 DB reload，无需重启）。
  - `/quota/qwen/sectoken` 已删除；`/quota`、`/quota/minimax`、`/balance/deepseek`、`/quota/stepfun` 保持原样。
  - **不要**在 pass-through target 里写容器名 `qwen-cli`/`nginx`，因为同一 DB 配置也被 Helix 的 LiteLLM 读取；只能用 `serverhome.tail2e6efb.ts.net:8081`。

## 职责边界

- Qwen 凭证（Cookie、`bl` OAuth）只在本容器挂载；`ai-balance-service`、LiteLLM 不持有它们。
- 公网 `/quota/qwen` 等入口的 60s 缓存属于 nginx，不在本仓库；本服务内部还有 token-plan 10s / free 120s 缓存。
- 只有 serverhome 跑 `qwen-cli`；x1tablet 不再运行桥接或刷新 OAuth。

## 接口

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/healthz` | `{ok, cli, accounts, skills, accounts_error}` |
| GET | `/accounts` | 已配置账号及能力（profile / cookie / tokenPlan / freeTier） |
| GET | `/quota/token-plan[?account=<name>][&refresh=1]` | Token Plan 读数；`accounts[]` 每项 `{account,status,remainingPercent,windows,source,error?}` |
| GET | `/quota/free[?account=<name>][&refresh=1]` | PAYG free-tier 读数；`accounts[]` 每项 `{account,status,remainingPercent,models,usableModels,totalTokens,reason?}` |
| POST | `/quota/qwen[?refresh=1]` | 聚合快照 `{accounts, free_accounts, fetchedAt}`，给 LiteLLM / ai-balance-service |
| GET | `/bl/accounts` | `bl config list` 的 profiles + active |
| POST | `/bl/exec` | 只读白名单执行 `bl` |
| GET | `/skills`、`/skills/<name>`、`/skills/<name>/files/<path>` | 本地 `~/.bailian/skills` 的 skill 列表 / `SKILL.md` / 附带文件 |

- 错误形态：未知账号 404，非法参数 400，命令不在白名单 403，超时 504，快照计算失败 503（方便上游重试/切换）。
- `POST /bl/exec` body：`{"account": "<账号名或profile>", "args": [...], "timeout": 30}`；`account` 注入 `--config <profile>`（无状态，按请求切换），省略则用 CLI active profile（当前 `qwen-mintgreen`）。参数数组中不允许自带 `--config`。
- 只读白名单：`config list`、`auth status`、`usage {token-plan,coding-plan,summary,stats,models,overview,trend,dimensions,breakdown}`、`benefit free-tier`（不含 `free-quota-only`）、`skill {list,get,search}`。写设置 / 登录 / 生成类命令一律 403，以后要放开需改 `allowed_read_only_args()`。

## 账号与凭据

- 账号注册表：仓库根 `accounts.json`（挂载 `/config/accounts.json:ro`，无密钥），字段 `name/label/profile/cookie{file,console}/tokenPlan/freeTier`。当前三个账号：
  - `main`：qianwen console cookie + profile `token-plan`，`tokenPlan=true`
  - `mintgreen`：bailian console cookie + profile `qwen-mintgreen`，`tokenPlan=true, freeTier=true`
  - `qwen-payg`：profile `qwen-payg`，`tokenPlan=false, freeTier=true`
  - `zcore`：bailian console cookie + OAuth profile `qwen-zcore`，`tokenPlan=true, freeTier=true`；Text 免费额度为空（只返回 Vision 免费额度），`/quota/free` 以 `status=ok, models=0, remainingPercent=100, note=no Text free-tier models` 保留该账号
- 同一账号的 cookie 与 CLI 两条路**并行竞速，先成功者胜**。`tokenPlan`/`freeTier` 决定参与哪类聚合；增加账号 = 改 `accounts.json` + 放 cookie（可选）+ 已有 `bl` profile，然后 `docker compose up -d`（无需 rebuild）。
- Cookie 文件在仓库目录 `cookies/`（**gitignore**，600）：`qwen-console-cookie`（千问控制台）、`qwen-console-cookie-mintgreen`（百炼控制台）。2026-12-24 从 x1tablet 迁移，只维护这一份。
- `./.bailian`（gitignored，容器 `/home/bridge/.bailian`，rw）：OAuth profiles + `skills/`（当前 27 个百炼 skill）。2026-12-24 从 x1tablet 可用状态复制并迁入本仓库；宿主机 `/home/dr/.bailian` 为指向仓库的软链（serverhome 旧配置备份在 `/home/dr/.bailian.bak-20261224-010617`）。
- `bl` 二进制 2.25.0：`/home/dr/.local/share/bailian-cli/current/bl`，以**相同绝对路径**只读挂载到容器（`current` 软链指向 versions/2.25.0）；更新用宿主机 `bl update`，容器内自动更新只读失败会打 warning。
- 注意：`bl` 进程全局互斥（`_cli_lock`），手工在宿主机用同一 profile 并发跑 `bl` 可能弄坏 OAuth；`bl usage free` 已弃用，free-tier 用 `bl benefit free-tier --model-type text --all --output json --quiet`（输出 `{items:[...]}`，stdout 可能有 warning JSON 前缀，解析要跳过）。
- 缓存：token-plan 快照 TTL 10s，free 快照 120s；单飞 + stale-while-revalidate，`?refresh=1` 强制刷新；HTTP 超时 8s、`bl` 超时 12s（低于 LiteLLM 30s 与 ai-balance-service 15s）。

## 修改与部署

```sh
cd /srv/dockers/qwen-cli.docker
# 改 accounts.json（无需 rebuild）
docker compose up -d
# 改代码 / Dockerfile
docker compose up -d --build
curl -s http://serverhome.tail2e6efb.ts.net:8081/qwen-cli/healthz
docker exec qwen-cli python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:4101/quota/qwen', data=b'{}', timeout=25).read()[:300])"
docker exec nginx nginx -t && docker exec nginx nginx -s reload   # 改 nginx 配置后
git add -A && git commit && git push origin main
```

- 容器无 host 端口：不要从 serverhome 宿主机直接 curl `127.0.0.1:4101`；走 nginx `:8081/qwen-cli/...` 或 `docker exec qwen-cli ...`。
- 代码 / compose 改动后 `docker compose up -d --build`；只改 `accounts.json` 重新 `up -d` 让绑定挂载生效即可。
- 若 OAuth 失效：在 serverhome（或进容器）执行 `bl auth login --oauth --config <profile>` 重新登录；cookie 过期就重新导出后覆盖 `cookies/<file>` 并 `chmod 600`。

## 验证

```sh
curl -s http://serverhome.tail2e6efb.ts.net:8081/qwen-cli/healthz
curl -s 'http://serverhome.tail2e6efb.ts.net:8081/qwen-cli/quota/token-plan?account=mintgreen'
curl -s -X POST -H 'content-type: application/json' -d '{}' \
  http://serverhome.tail2e6efb.ts.net:8081/qwen-cli/quota/qwen
curl -s -X POST -H 'content-type: application/json' \
  -d '{"args":["config","list","--output","json"]}' \
  http://serverhome.tail2e6efb.ts.net:8081/qwen-cli/bl/exec
curl -s http://serverhome.tail2e6efb.ts.net:8081/qwen-cli/skills | head -c 300
# 端到端（dsh-balance 数据源）
curl -s https://litellm.tail2e6efb.ts.net/quota
```

期望：`/quota` 所有 provider `ok`；`qwen` 取第一个有余额账号（当前 mintgreen），`free` 按 `qwen-payg` + `mintgreen` 加权；`/bl/exec` 只读命令 200、`auth login` 403。

## Aliyun CLI / MCP（2026-12-24 合并）

- 二进制：Alibaba Cloud CLI **3.7.0**，静态 x86-64 Go 约 104 MB，仓库 `bin/aliyun`（gitignored）→ 容器 `/usr/local/bin/aliyun` 只读挂载；宿主机 `/home/dr/.local/bin/aliyun` 是指向它的软链。
- 认证：OAuth profile `default` 在仓库 `.aliyun/config.json`（gitignored，0600；mode OAuth、CN、cn-hangzhou、账号 root 1485550548588583，2026-12-24 浏览器登录）；容器挂载 `.aliyun` 到 `/home/bridge/.aliyun`（rw），CLI 自动刷新 token 并写回；宿主机 `/home/dr/.aliyun` 为软链。
- 进程：`aliyun utils mcp-proxy --region-type CN --port 8088 --host 0.0.0.0 --no-browser --skip-mcp-oauth true`，用 OAuth profile 的 STS 换 MCP token；列表 20 个 OpenAPI MCP server / 410 个工具（`cms` 单独 291 个），路径 `/accounts/1485550548588583/system/<Product>/<server>/id/<id>/mcp`，重启稳定。MCP proxy 约 22–25 MiB RSS（宿主裸跑探测约 44 MB）。
- LiteLLM 只注册实际常用的 2 个（`POST /v1/mcp/server`，`allow_all_keys: true`，`auth_type: none`，active）：`aliyun_ecs`（5 个只读工具：DescribeInstances/InstanceStatus/Regions/SecurityGroupAttribute/Zones）和 `aliyun_oss`（10 个只读工具：ListBuckets/ListObjectsV2/GetBucketStat/GetBucketInfo/ACL/Policy 等）；URL 用 `http://serverhome.tail2e6efb.ts.net:8081/aliyun/accounts/.../mcp`。其余产品（含 9-server 临时核心集）已删/不注册，按需再加。20 个列表里没有独立域名/DNS/CDN/流量 MCP server，这些直接用 `aliyun` CLI（容器内或宿主机软链）。
- 容器内验证：`docker exec qwen-cli aliyun version`、`docker exec qwen-cli aliyun configure list`、`docker logs qwen-cli --tail 20`；nginx `curl -X POST -H 'Accept: application/json, text/event-stream' ... http://serverhome.tail2e6efb.ts.net:8081/aliyun/accounts/.../mcp` 做 initialize。DSH 的 `litellm-mcp-sync.timer` 每天 02:15 同步 LiteLLM active MCP 到 x1tablet DSH profile。
- 注意：`aliyun` CLI 是账号 root 权限；接口只在内网/tailnet allowlist 的 8081 上，无应用层鉴权，不要转发到公网。

## 相关仓库（别删错）

- `ai-balance-service.docker`：serverhome `/srv/dockers/ai-balance-service.docker`，备实例在 `nginxNet` 的 `ai-balance-service:4120`；pi0wh 跑主实例（`0.0.0.0:4120`，armv6 保持 `node:20-alpine`）。它通过 LiteLLM `/quota/qwen` 读取本服务的 `accounts[]` / `free_accounts[]`；改快照 schema 时两个仓库一起改。
- `dsh-balance`：DSH Web UI 插件，消费 `https://litellm.tail2e6efb.ts.net/quota`。x1tablet 的 DSH profile `web` 用 `link:/home/dr/workspace/dsh-balance`，**该目录必须保留**（已从 GitHub 恢复，含插件不含旧 `gateway/`）。
- `nginx.docker`：serverhome `/srv/dockers/nginx.docker`，8081 的 `/qwen-cli/`、`/aliyun/` 路由与 `ai_balance_pool`（`conf.d/14-ai-balance-internal.conf`）。原 `aliyun-cli.docker` 仓库已删除；其技能已移到本仓库 `skills/aliyun-cli/SKILL.md`。
- `epaper-balance`（pi0wh `/home/dr/epaper-balance`）：每 10 分钟拉 `http://127.0.0.1:4120/api/balance/snapshot`，依赖 pi0wh 上的 `ai-balance-service` 正常。
