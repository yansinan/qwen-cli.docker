---
name: aliyun-cli
description: Operate the Alibaba Cloud CLI 3.7.0 and its OpenAPI MCP proxy inside qwen-cli.docker on serverhome; covers the merged layout, OAuth profile, LiteLLM MCP registrations, and resource profile.
version: 1.1.0
author: yansinan
license: MIT
metadata:
  hermes:
    tags: [aliyun, aliyun-cli, mcp, openapi, serverhome, docker, qwen-cli]
    related_skills: [qwen-cli, ai-balance-service]
---

# aliyun-cli 项目技能（已合并进 qwen-cli.docker）

原独立仓库/容器 `aliyun-cli.docker` 已于 2026-12-24 合并进 `qwen-cli.docker` 并删除；现在阿里云 CLI 的二进制、OAuth 凭证和 MCP proxy 都随 `qwen-cli` 容器运行。源码真相：serverhome `/srv/dockers/qwen-cli.docker`（dockers 子模块）。

## 当前布局

- 二进制：`/srv/dockers/qwen-cli.docker/bin/aliyun`（gitignored；Alibaba Cloud CLI 3.7.0，静态 x86-64 Go，约 104 MB），容器内 `/usr/local/bin/aliyun` 只读挂载；宿主机 `/home/dr/.local/bin/aliyun` 是指向仓库的软链。
- 凭证：`/srv/dockers/qwen-cli.docker/.aliyun/config.json`（gitignored，0600；profile `default`，mode OAuth，CN，region `cn-hangzhou`，账号 root `1485550548588583`，2026-12-24 完成浏览器 OAuth）；容器挂载到 `/home/bridge/.aliyun`（rw，`HOME=/home/bridge`），CLI 自动刷新临时 STS 并写回；宿主机 `/home/dr/.aliyun` 是软链。
- 进程：`qwen-cli` 容器的 `entrypoint.sh` 同时运行：
  - `python3 /app/qwen_cli.py`（4101；Qwen/Bailian 配额 + `/bl/*` + `/skills`）
  - `/usr/local/bin/aliyun utils mcp-proxy --region-type CN --port 8088 --host 0.0.0.0 --no-browser --skip-mcp-oauth true`
  任一进程退出，容器退出并由 `restart: unless-stopped` 重启两者。
- nginx（serverhome 8081 内部 server，`/srv/dockers/nginx.docker/conf.d/14-ai-balance-internal.conf`）：
  - `/qwen-cli/` → `http://qwen-cli:4101/`
  - `/aliyun/` → `http://qwen-cli:8088/`（旧 `/aliyun-mcp/` 已删除；`location = /aliyun` 302 到 `/aliyun/`）
  - 仅 127.0.0.1 / 172.16.0.0/12 / 100.64.0.0/10 / 192.168.1.0/24 可访问，无应用层鉴权；`aliyun` 是账号 root 权限，不要暴露公网。
- 镜像仍是 `qwen-cli:local`（`python:3.13-slim`，alpine 不再需要）；容器内 aliyun MCP proxy 实测约 22–25 MiB RSS（宿主裸跑探测约 44 MB）；二进制在宿主机不在镜像层。

## MCP

`aliyun` 3.7.0 内置 `aliyun utils mcp-proxy`：用 CLI OAuth profile 的 STS token 换 MCP access token，再代理到阿里云 OpenAPI MCP Server。启动后列出 20 个产品 MCP server（共 410 个工具；`cms` 单独 291 个），路径形如 `/accounts/1485550548588583/system/<Product>/<server>/id/<id>/mcp`，重启稳定。

LiteLLM 当前**只注册实际常用的 2 个**（`POST /v1/mcp/server`，`allow_all_keys: true`，`auth_type: none`，active）：

| server_name | 工具数 | 工具 |
|---|---|---|
| `aliyun_ecs` | 5 | DescribeInstances / DescribeInstanceStatus / DescribeRegions / DescribeSecurityGroupAttribute / DescribeZones |
| `aliyun_oss` | 10 | ListBuckets / ListObjectsV2 / GetBucketStat / GetBucketInfo / GetBucketLocation / GetBucketAcl / GetBucketPolicy / GetObjectAcl / HeadObject / DescribeRegions |

- URL：`http://serverhome.tail2e6efb.ts.net:8081/aliyun/accounts/1485550548588583/system/Ecs/ecs-basic/id/pzyrO4EhBvw3XGkT/mcp`（OSS 为 `.../Oss/oss-basic/id/mKVJjMhwfkuDSb8U/mcp`）。
- 其他 18 个 server（vpc、sls、actiontrail、resourcecenter、quotas、bss、ram、cms、cloudcontrol、terraform、rabbitmq、datahub、cloudphone、PaiCopilot、config-compliance-pack、ims-governancereport、terraform-module、agentbridge-mysql）未注册；此前临时注册过的 7 个核心 server 已用 `DELETE /v1/mcp/server/<id>` 删除。需要时用 `docker logs qwen-cli` 找路径再 `POST /v1/mcp/server`。
- 20 个列表里没有独立的域名/DNS/CDN/流量 MCP server；这些直接用 `aliyun` CLI（`aliyun alidns ...`、`aliyun cdn ...` 等，容器内 `docker exec qwen-cli aliyun ...` 或宿主机软链）。
- DSH 侧：x1tablet 的 `litellm-mcp-sync.timer` 每天 02:15 把 LiteLLM 所有 active MCP server 同步进 DSH web profile（有变更会重启 dsh-web），所以只会出现 `aliyun_ecs`、`aliyun_oss`。

## 常用命令

```sh
cd /srv/dockers/qwen-cli.docker
docker compose up -d --build            # 修改代码/entrypoint 后重建
docker exec qwen-cli aliyun version     # 3.7.0
docker exec qwen-cli aliyun configure list
docker exec qwen-cli aliyun ecs DescribeRegions --region cn-hangzhou
docker logs qwen-cli --tail 30          # 20 个 MCP server 路径
docker exec nginx nginx -t && docker exec nginx nginx -s reload
curl -s -X POST -H 'content-type: application/json' \
  -H 'Accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"probe","version":"1"}}}' \
  http://serverhome.tail2e6efb.ts.net:8081/aliyun/accounts/1485550548588583/system/Ecs/ecs-basic/id/pzyrO4EhBvw3XGkT/mcp
```

- 若 OAuth 失效：在 serverhome 进容器或宿主机软链执行 `aliyun configure --mode OAuth --profile default` 重新浏览器授权（写回仓库 `.aliyun/config.json`）。
- 宿主机 `aliyun`/`bl` 软链分别指向 qwen-cli 仓库的 `bin/aliyun`、`.aliyun`、`.bailian`；不要删这些目录，凭证不在 git（`.gitignore` + `.dockerignore`）。
- `archive-files-dr` 等 OSS 用量可用 `aliyun_oss` MCP 的 `GetBucketStat`/`ListObjectsV2`，或 CloudMonitor `acs_oss_dashboard` 指标（`MeteringStorageUtilization`、`MeteringInternetTX/RX`、`MeteringGetRequest` 等，需 `--region cn-beijing`、Dimensions `{"BucketName":"archive-files-dr"}`）。
