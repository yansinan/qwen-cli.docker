#!/bin/sh
set -eu

# Aliyun CLI OpenAPI MCP proxy. Binary is bind-mounted at /usr/local/bin/aliyun;
# OAuth profile lives in $HOME/.aliyun (mounted from the repo's .aliyun/).
/usr/local/bin/aliyun utils mcp-proxy \
  --region-type CN \
  --port 8088 \
  --host 0.0.0.0 \
  --no-browser \
  --skip-mcp-oauth true &
aliyun_pid=$!

python3 /app/qwen_cli.py &
qwen_pid=$!

cleanup() {
  kill "$aliyun_pid" "$qwen_pid" 2>/dev/null || true
  wait "$aliyun_pid" 2>/dev/null || true
  wait "$qwen_pid" 2>/dev/null || true
}
trap 'cleanup; exit 0' TERM INT

# If either process exits, stop the container (restart: unless-stopped brings
# both back) instead of serving a half-broken gateway.
while kill -0 "$aliyun_pid" 2>/dev/null && kill -0 "$qwen_pid" 2>/dev/null; do
  sleep 2
done
cleanup
exit 1
