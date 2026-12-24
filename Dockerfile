# glibc (not musl) because the official Bailian CLI is a glibc-only ELF binary.
FROM python:3.13-slim

RUN useradd --uid 1000 --home-dir /home/bridge --create-home --shell /usr/sbin/nologin bridge

WORKDIR /app
COPY --chmod=644 qwen_cli.py /app/qwen_cli.py
COPY --chmod=755 entrypoint.sh /entrypoint.sh

ENV PYTHONUNBUFFERED=1 \
    HOME=/home/bridge \
    QWEN_CLI_PORT=4101 \
    QWEN_CLI_BIND=0.0.0.0 \
    QWEN_CLI_ACCOUNTS=/config/accounts.json \
    QWEN_CLI_COOKIE_DIR=/run/qwen-cli/cookies \
    QWEN_CLI_BL_BIN=/home/dr/.local/share/bailian-cli/current/bl \
    QWEN_CLI_SKILLS_DIR=/home/bridge/.bailian/skills

EXPOSE 4101 8088

HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
  CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:4101/healthz',timeout=4)" || exit 1

CMD ["/entrypoint.sh"]
