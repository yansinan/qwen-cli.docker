# ZCore 新账号待办（X1 Tablet 继续）

## 现状（serverhome 已完成）

- LiteLLM 凭据：`qwenTokenPlanZcore`（Token Plan key）、`qwenZcorePayg`（PAYG key）。
- LiteLLM 模型组：`qwen-deepseek-flash-zcore`、`qwen-deepseek-pro-zcore`、`qwen-image-latest-zcore`、`qwen-image-fast-latest-zcore`，全部实测 200。
- fallback 链已插入 `-zcore`（mintgreen 之后、native/payg 之前），`/fallback/*` 已生效。
- 免费额度定时刷新 `~/.hermes/scripts/sync-free-models.py` 已加 zcore（`profile=qwen-zcore`、`cred=qwenZcorePayg`、id 前缀 `free-zcore-`）；当前因无控制台登录而 SKIP，不报错、不删其 deployment。

## 剩余：ZCore 控制台凭证（只能在 X1 Tablet 上做，需浏览器登录）

ZCore 的 Token Plan 额度 / 免费额度都只能读控制台（cookie 或 `bl` OAuth），API key 读不到。

二选一：

1. `bl` OAuth profile（推荐，容器和宿主机都能用）：
   ```sh
   bl auth login --oauth --config qwen-zcore
   # 浏览器登录 ZCore 账号后，确认：
   bl --config qwen-zcore auth status
   bl --config qwen-zcore usage token-plan --output json
   bl --config qwen-zcore benefit free-tier --model-type text --all --output json --quiet | head
   ```
   产生的 profile 要落到 `qwen-cli.docker/.bailian/config.json`（serverhome 的 `.bailian` 是唯一维护副本；X1 Tablet 上的 profile 需合并/拷贝回 serverhome）。

2. 或者导出 ZCore 的百炼控制台 cookie（`bailian.console.aliyun.com`，浏览器复制整条 Cookie 头，单行文本）：
   - 放 `qwen-cli.docker/cookies/qwen-console-cookie-zcore`（`chmod 600`，不入库）。
   - `accounts.json` 对应 `"cookie": {"file": "qwen-console-cookie-zcore", "console": "bailian"}`。

## serverhome 侧收尾（凭证到位后）

1. `accounts.json` 增加占位（若还没加）：
   ```json
   {
     "name": "zcore",
     "label": "ZCore",
     "profile": "qwen-zcore",
     "cookie": { "file": "qwen-console-cookie-zcore", "console": "bailian" },
     "tokenPlan": true,
     "freeTier": false
   }
   ```
   注意：`freeTier` 先留 `false`——`ai-balance-service` 的 `free` 聚合只要有一个 `failed` 账号整张卡就失败；等 `bl benefit free-tier --config qwen-zcore` / cookie 能读数后再改 `true`。
   占位条目单独写上时，`qwen` Token Plan 聚合会忽略 `failed` 账号，可以接受。
2. 应用挂载（accounts.json 是单文件 bind mount，需重建容器）：
   ```sh
   cd /srv/dockers/qwen-cli.docker && docker compose up -d --force-recreate
   curl -s 'http://serverhome.tail2e6efb.ts.net:8081/qwen-cli/quota/token-plan?account=zcore&refresh=1'
   ```
3. 免费额度定时刷新验证：
   ```sh
   python3 /home/dr/.hermes/scripts/sync-free-models.py --dry-run
   ```
   应出现 `account zcore: N eligible free model(s)`，正常不再 DELETE 它的 deployment；确认后跑非 dry-run。
4. 验证通过后 README「Accounts」表补一行 zcore。

## 参考

- 源 key 在 serverhome `/srv/dockers/liteLLM.docker/.envQwenZcore`、`.envQwenZcorePAYG`（不入库）。
- 流程背景：`~/.hermes/skills/local_share/back-end/litellm-gateway-ops/references/two-tier-token-plan-ladder.md`。
- 本仓库 `skills/qwen-cli/SKILL.md`、`README.md`。

## 进度（2026-12-24 19:40 CST）

- ZCore 令牌计划控制台 Cookie 已从 X1 Tablet 浏览器登录获取，落到 `cookies/qwen-console-cookie-zcore`（600），`accounts.json` 已加 `zcore`。
- `docker compose up -d --force-recreate` 后 `/quota/token-plan?account=zcore&refresh=1` 返回 `status=ok, remainingPercent=99.5998, source=cookie`。
- 免费额度仍待 `bl auth login --oauth --config qwen-zcore`（`/quota/free?account=zcore` 报 `No console access token found`，cookie 不覆盖 free-tier），因此 `freeTier` 仍为 false、`sync-free-models.py --dry-run` 仍 SKIP zcore，不删其 deployment。

## OAuth 授权完成（2026-12-24 19:57 CST）

- X1 Tablet 浏览器已完成 ZCore 阿里云 OAuth 授权；成功写入 serverhome `.bailian/config.json` profile `qwen-zcore`（console=true, openapi=true）。
- 注意：宿主机 `bl` 在 `~/.bailian` 为软链时会报 `OAuth session file access failed`（secure store 用 lstat 要求真实目录）；宿主机 OAuth 操作需加 `BAILIAN_CONFIG_DIR=/srv/dockers/qwen-cli.docker/.bailian`，容器内直接用 `/home/bridge/.bailian` 不受影响。
- `bl benefit free-tier --model-type text --all` 对 zcore 返回 `{items:[], total:0}`，`/quota/free?account=zcore` 为 `no Text free-tier rows`；因此 `accounts.json` 的 `freeTier` 保持 `false`，不进入免费额度聚合以免整卡失败。
- `sync-free-models.py --dry-run` 输出 `account zcore: 0 eligible free model(s)`、`would add/delete: []`，非 dry-run 运行只写日志、无增删。
