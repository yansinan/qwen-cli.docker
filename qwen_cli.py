#!/usr/bin/env python3
"""qwen-cli — Qwen / Bailian quota bridge and `bl` CLI gateway.

One container, two jobs (internal-only; served on the docker `nginxNet` network
through the serverhome nginx `/qwen-cli/` route, no host port):

1. Quota bridge for LiteLLM pass-through `/quota/qwen` and the balance service:
   token-plan and PAYG free-tier readings for any number of accounts declared in
   ``accounts.json``. Each account may have a console cookie, a `bl` CLI profile,
   or both (both paths are raced; the first valid answer wins).
2. Agent-facing `bl` CLI gateway: account/profile listing, a read-only
   allow-listed argv runner, and the locally installed Bailian skill docs.

Endpoints
---------
    GET  /healthz
    GET  /accounts
    GET  /quota/token-plan[?account=<name>][&refresh=1]
    GET  /quota/free[?account=<name>][&refresh=1]
    POST /quota/qwen[?refresh=1]
    GET  /bl/accounts
    POST /bl/exec
    GET  /skills
    GET  /skills/<name>
    GET  /skills/<name>/files/<path>

Security
--------
No application auth: the nginx route only allows loopback, private LAN and
tailscale source ranges. Cookie contents and CLI credentials are never echoed.
`bl` runs as an argv list (never a shell); `/bl/exec` currently accepts only a
read-only allow-list of subcommands and injects `--config <profile>` for account
switching.
"""
from __future__ import annotations

import json
import os
import queue
import re
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(os.environ.get('QWEN_CLI_PORT', '4101'))
BIND = os.environ.get('QWEN_CLI_BIND', '0.0.0.0')
ACCOUNTS_FILE = os.environ.get('QWEN_CLI_ACCOUNTS', '/config/accounts.json')
COOKIE_DIR = os.environ.get('QWEN_CLI_COOKIE_DIR', '/run/qwen-cli/cookies')
BL_BIN = os.environ.get('QWEN_CLI_BL_BIN', '/usr/local/bin/bl')
SKILLS_DIR = os.environ.get(
    'QWEN_CLI_SKILLS_DIR',
    os.path.expanduser('~/.bailian/skills'),
)
BL_TIMEOUT_SECONDS = float(os.environ.get('QWEN_CLI_BL_TIMEOUT', '12'))
HTTP_TIMEOUT_SECONDS = float(os.environ.get('QWEN_CLI_HTTP_TIMEOUT', '8'))
TOKEN_CACHE_TTL = float(os.environ.get('QWEN_CLI_TOKEN_CACHE_TTL', '10'))
FREE_CACHE_TTL = float(os.environ.get('QWEN_CLI_FREE_CACHE_TTL', '120'))
EXEC_DEFAULT_TIMEOUT = float(os.environ.get('QWEN_CLI_EXEC_TIMEOUT', '30'))
EXEC_MAX_TIMEOUT = 60.0

USER_INFO_URL = 'https://platform-home.qianwenai.com/tool/user/info.json'
QIANWEN_USAGE_URL = 'https://cs-data.qianwenai.com/data/api.json'
QIANWEN_ORIGIN = 'https://platform.qianwenai.com'
QIANWEN_COMMODITY_CODE = os.environ.get(
    'QWEN_CLI_QIANWEN_COMMODITY_CODE', 'sfm_tokenplansolo_public_intl'
)
QIANWEN_CONSOLE_PARAM = {
    'console': 'ONE_CONSOLE',
    'consoleSite': 'QIANWENAI',
    'domain': 'platform.qianwenai.com',
    'productCode': 'p_efm',
    'protocol': 'V2',
    'switchUserType': 3,
}
BAILIAN_USAGE_URL = 'https://bailian-cs.console.aliyun.com/data/api.json'
BAILIAN_ORIGIN = 'https://bailian.console.aliyun.com'
BAILIAN_COMMODITY_CODE = 'sfm_tokenplansolo_public_cn'
BAILIAN_CONSOLE_PARAM = {
    'console': 'ONE_CONSOLE',
    'consoleSite': 'BAILIAN_ALIYUN',
    'domain': 'bailian.console.aliyun.com',
    'productCode': 'p_efm',
    'protocol': 'V2',
    'switchUserType': 3,
}
USAGE_API = 'zeldaHttp.apikeyMgr./tokenplan/personal/api/v2/usage'
BROWSER_UA = (
    'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 '
    '(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36'
)

# Read-only `bl` subcommands exposed through POST /bl/exec. Writes (auth login,
# config set/use, skill add/remove, free-quota-only, generation commands) are
# deliberately excluded until the gateway is opened up further.
_READ_ONLY_USAGE = {
    'token-plan',
    'coding-plan',
    'summary',
    'stats',
    'models',
    'overview',
    'trend',
    'dimensions',
    'breakdown',
}


def log(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def now_iso() -> str:
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())


def read_accounts() -> list[dict]:
    with open(ACCOUNTS_FILE, encoding='utf-8') as handle:
        document = json.load(handle)
    raw_accounts = document.get('accounts') if isinstance(document, dict) else None
    if not isinstance(raw_accounts, list):
        raise RuntimeError('accounts file has no accounts list')
    accounts: list[dict] = []
    for raw in raw_accounts:
        if not isinstance(raw, dict):
            continue
        name = str(raw.get('name') or '').strip()
        if not name:
            continue
        cookie = raw.get('cookie')
        cookie_spec = None
        if isinstance(cookie, dict) and cookie.get('file'):
            cookie_spec = {
                'file': str(cookie['file']),
                'console': str(cookie.get('console') or 'qianwen'),
            }
        accounts.append(
            {
                'name': name,
                'label': str(raw.get('label') or name),
                'profile': str(raw['profile']).strip() if raw.get('profile') else None,
                'cookie': cookie_spec,
                'tokenPlan': bool(raw.get('tokenPlan', True)),
                'freeTier': bool(raw.get('freeTier', False)),
            }
        )
    return accounts


def read_cookie(filename: str) -> str:
    path = filename if os.path.isabs(filename) else os.path.join(COOKIE_DIR, filename)
    try:
        with open(path, encoding='utf-8') as handle:
            value = handle.read().strip()
    except OSError:
        raise RuntimeError(f'cookie unreadable: {os.path.basename(path)}') from None
    if value.lower().startswith('cookie:'):
        value = value.split(':', 1)[1].strip()
    if not value:
        raise RuntimeError(f'cookie empty: {os.path.basename(path)}')
    return value


def http_json(
    url: str,
    *,
    cookie: str = '',
    data: bytes | None = None,
    headers: dict[str, str] | None = None,
    timeout: float | None = None,
) -> dict:
    merged = {
        'Cookie': cookie,
        'Accept': 'application/json',
        'User-Agent': BROWSER_UA,
    }
    merged.update(headers or {})
    request = urllib.request.Request(url, data=data, headers=merged)
    with urllib.request.urlopen(request, timeout=timeout or HTTP_TIMEOUT_SECONDS) as response:
        body = response.read().decode('utf-8', 'replace')
    try:
        return json.loads(body)
    except ValueError:
        raise RuntimeError('non-JSON response (anti-bot page or expired cookie)') from None


def console_usage(cookie_value: str, console: str, timeout: float) -> dict:
    """Read the Token Plan usage window through a console cookie."""
    if console == 'qianwen':
        origin = QIANWEN_ORIGIN
        user_info = http_json(
            USER_INFO_URL,
            cookie=cookie_value,
            headers={'Origin': origin, 'Referer': origin + '/'},
            timeout=timeout,
        )
        token = (user_info.get('data') or {}).get('secToken')
        if not isinstance(token, str) or not token:
            raise RuntimeError('secToken missing from user-info response')
        usage_url = QIANWEN_USAGE_URL
        commodity = QIANWEN_COMMODITY_CODE
        console_param = QIANWEN_CONSOLE_PARAM
        sec = token
    elif console == 'bailian':
        origin = BAILIAN_ORIGIN
        usage_url = BAILIAN_USAGE_URL
        commodity = BAILIAN_COMMODITY_CODE
        console_param = BAILIAN_CONSOLE_PARAM
        sec = ''
    else:
        raise RuntimeError(f'unknown console {console!r}')
    params = json.dumps(
        {
            'Api': USAGE_API,
            'V': '1.0',
            'Data': {'commodityCode': commodity, 'cornerstoneParam': console_param},
        }
    )
    form = urllib.parse.urlencode(
        {
            'product': 'sfm_bailian',
            'action': 'BroadScopeAspnGateway',
            'sec_token': sec,
            'region': 'cn-beijing',
            'params': params,
        }
    ).encode()
    query = urllib.parse.urlencode(
        {'product': 'sfm_bailian', 'action': 'BroadScopeAspnGateway', 'api': USAGE_API}
    )
    envelope = http_json(
        f'{usage_url}?{query}',
        cookie=cookie_value,
        data=form,
        headers={
            'Content-Type': 'application/x-www-form-urlencoded',
            'Origin': origin,
            'Referer': origin + '/',
        },
        timeout=timeout,
    )
    inner = (((envelope or {}).get('data') or {}).get('DataV2') or {}).get('data') or {}
    code = inner.get('code')
    if inner.get('success') is False or (
        isinstance(code, str) and code.upper() not in ('SUCCESS', '200')
    ):
        reason = inner.get('errorCode') or inner.get('errorMsg') or 'invalid response'
        raise RuntimeError(f'{console}: {reason}')
    usage = inner.get('data')
    if not isinstance(usage, dict):
        raise RuntimeError(f'{console}: no usage data')
    return usage


def cli_available() -> bool:
    return os.path.exists(BL_BIN) and os.access(BL_BIN, os.X_OK)


_cli_lock = threading.Lock()


def run_bl(
    args: list[str],
    *,
    profile: str | None = None,
    timeout: float | None = None,
) -> subprocess.CompletedProcess:
    command = [BL_BIN]
    if profile:
        command += ['--config', profile]
    command += list(args)
    # One `bl` process at a time: concurrent OAuth refreshes of the shared
    # config.json can leave the CLI reporting "the previous OAuth refresh did
    # not finish safely".
    with _cli_lock:
        return subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=timeout or BL_TIMEOUT_SECONDS,
            stdin=subprocess.DEVNULL,
        )


def json_values(text: str) -> list:
    """Decode every top-level JSON value in CLI output (warnings included)."""
    decoder = json.JSONDecoder()
    values = []
    index = 0
    while index < len(text):
        if text[index] not in '{[':
            index += 1
            continue
        try:
            value, end = decoder.raw_decode(text, index)
        except ValueError:
            index += 1
            continue
        values.append(value)
        index = end
    return values


def cli_error(values: list) -> str | None:
    for value in values:
        if isinstance(value, dict) and isinstance(value.get('error'), dict):
            error = value['error']
            message = error.get('message') or error
            return str(message)[:180]
    return None


def run_bl_json(
    args: list[str],
    *,
    profile: str | None = None,
    timeout: float | None = None,
) -> list:
    completed = run_bl(args, profile=profile, timeout=timeout)
    values = json_values(completed.stdout)
    if not values:
        values = json_values(completed.stderr)
    if completed.returncode != 0:
        reason = cli_error(values)
        if not reason:
            lines = (completed.stderr or completed.stdout or '').strip().splitlines()
            reason = lines[-1][:180] if lines else f'exit {completed.returncode}'
        raise RuntimeError(f'bl failed: {reason}')
    return values


def cli_token_plan(profile: str) -> dict:
    values = run_bl_json(
        ['usage', 'token-plan', '--output', 'json'],
        profile=profile,
    )
    payload = next(
        (
            value
            for value in values
            if isinstance(value, dict) and any(str(key).startswith('per') for key in value)
        ),
        None,
    )
    if payload is None:
        reason = cli_error(values)
        if reason:
            raise RuntimeError(reason)
        raise RuntimeError('cli returned no token-plan data')
    if payload.get('hasQuotaData') is False:
        raise RuntimeError('cli reported no quota data')
    return {str(key): value for key, value in payload.items() if str(key).startswith('per')}


def cli_free_reading(profile: str, account: str) -> dict:
    values = run_bl_json(
        [
            'benefit',
            'free-tier',
            '--model-type',
            'text',
            '--all',
            '--output',
            'json',
            '--quiet',
        ],
        profile=profile,
    )
    items = next(
        (
            value.get('items')
            for value in values
            if isinstance(value, dict) and isinstance(value.get('items'), list)
        ),
        None,
    )
    if items is None:
        reason = cli_error(values)
        if reason:
            raise RuntimeError(reason)
        raise RuntimeError('cli returned no free-tier items')
    rows = [
        row
        for row in items
        if isinstance(row, dict)
        and str(row.get('type', '')).lower() == 'text'
        and isinstance(row.get('remainingPercent'), (int, float))
        and not isinstance(row.get('remainingPercent'), bool)
    ]
    if not rows:
        # A console can legitimately report zero Text free-tier rows (e.g. an
        # account that only has Vision/Audio free quotas). Keep the account in
        # the snapshot instead of failing the whole Free aggregate.
        return {
            'account': account,
            'status': 'ok',
            'remainingPercent': 100.0,
            'models': 0,
            'usableModels': 0,
            'totalTokens': 0,
            'note': 'no Text free-tier models',
        }
    weighted = []
    for row in rows:
        total = row.get('total')
        weight = (
            float(total)
            if isinstance(total, (int, float))
            and not isinstance(total, bool)
            and total > 0
            else 1.0
        )
        weighted.append((float(row['remainingPercent']), weight))
    total_weight = sum(weight for _, weight in weighted)
    remaining = sum(percent * weight for percent, weight in weighted) / total_weight
    usable_count = sum(1 for row in rows if row['remainingPercent'] > 0)
    return {
        'account': account,
        'status': 'ok' if usable_count > 0 else 'exhausted',
        'remainingPercent': round(remaining, 4),
        'models': len(rows),
        'usableModels': usable_count,
        'totalTokens': round(total_weight, 4),
    }


def usage_windows(usage: dict) -> list[dict]:
    windows = []
    for key, raw in usage.items():
        if not (key.startswith('per') and key.endswith('Percentage')):
            continue
        prefix = key[3 : -len('Percentage')]
        try:
            percent = float(raw)
        except (TypeError, ValueError):
            continue
        used = percent if percent > 1 else percent * 100
        remaining = max(0.0, min(100.0, 100.0 - used))
        window = {
            'label': {'5Hour': '5h', '1Week': 'week', '1Month': 'month'}.get(
                prefix, prefix.lower() or 'window'
            ),
            'remainingPercent': round(remaining, 4),
        }
        try:
            reset_ms = float(usage.get(f'per{prefix}ResetTime'))
            if reset_ms > 0:
                window['resetAt'] = time.strftime(
                    '%Y-%m-%dT%H:%M:%SZ', time.gmtime(reset_ms / 1000.0)
                )
        except (TypeError, ValueError):
            pass
        windows.append(window)
    return windows


def token_plan_reading(name: str, usage: dict, source: str) -> dict:
    windows = usage_windows(usage)
    if not windows:
        raise RuntimeError('no usage windows')
    remaining = min(window['remainingPercent'] for window in windows)
    return {
        'account': name,
        'status': 'ok' if remaining > 0 else 'exhausted',
        'remainingPercent': remaining,
        'windows': windows,
        'source': source,
    }


def read_token_plan_account(account: dict) -> dict:
    """Read one account's token plan: cookie and CLI race, fastest valid wins."""
    name = account['name']
    attempts = []
    if account.get('cookie'):
        cookie_spec = account['cookie']
        attempts.append(
            (
                'cookie',
                lambda spec=cookie_spec: console_usage(
                    read_cookie(spec['file']),
                    spec['console'],
                    HTTP_TIMEOUT_SECONDS,
                ),
            )
        )
    if account.get('profile'):
        profile = account['profile']
        attempts.append(('cli', lambda profile=profile: cli_token_plan(profile)))
    if not attempts:
        return {
            'account': name,
            'status': 'failed',
            'error': 'no cookie or profile configured',
        }
    if len(attempts) == 1:
        source, fn = attempts[0]
        try:
            return token_plan_reading(name, fn(), source)
        except Exception as error:  # noqa: BLE001 - short reason only
            return {
                'account': name,
                'status': 'failed',
                'error': f'{source}: {type(error).__name__}: {str(error)[:140]}',
            }

    results: queue.Queue = queue.Queue()

    def worker(source: str, fn) -> None:
        try:
            results.put((True, token_plan_reading(name, fn(), source)))
        except Exception as error:  # noqa: BLE001 - short reason only
            results.put((False, f'{source}: {type(error).__name__}: {str(error)[:140]}'))

    for source, fn in attempts:
        threading.Thread(target=worker, args=(source, fn), daemon=True).start()
    errors = []
    deadline = time.monotonic() + max(HTTP_TIMEOUT_SECONDS, BL_TIMEOUT_SECONDS) + 2
    for _ in attempts:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            errors.append('timeout')
            break
        try:
            ok, value = results.get(timeout=remaining)
        except queue.Empty:
            errors.append('timeout')
            break
        if ok:
            return value
        errors.append(value)
    return {'account': name, 'status': 'failed', 'error': ' ; '.join(errors)}


def compute_token_plan_snapshot() -> dict:
    accounts = [account for account in read_accounts() if account.get('tokenPlan')]
    results: list[dict | None] = [None] * len(accounts)
    threads = []
    for index, account in enumerate(accounts):
        def worker(index=index, account=account) -> None:
            results[index] = read_token_plan_account(account)

        thread = threading.Thread(target=worker, daemon=True)
        thread.start()
        threads.append(thread)
    deadline = time.monotonic() + max(HTTP_TIMEOUT_SECONDS, BL_TIMEOUT_SECONDS) + 3
    for thread in threads:
        thread.join(max(0.0, deadline - time.monotonic()))
    entries = []
    for index, account in enumerate(accounts):
        result = results[index]
        if result is None:
            result = {'account': account['name'], 'status': 'failed', 'error': 'timeout'}
        entries.append(result)
    return {'accounts': entries, 'fetchedAt': now_iso()}


def compute_free_snapshot() -> dict:
    accounts = [account for account in read_accounts() if account.get('freeTier')]
    entries = []
    for account in accounts:
        name = account['name']
        if not account.get('profile'):
            entries.append(
                {'account': name, 'status': 'failed', 'reason': 'no profile configured'}
            )
            continue
        try:
            entries.append(cli_free_reading(account['profile'], name))
        except Exception as error:  # noqa: BLE001 - short reason only
            entries.append(
                {
                    'account': name,
                    'status': 'failed',
                    'reason': f'{type(error).__name__}: {str(error)[:140]}',
                }
            )
    return {'accounts': entries, 'fetchedAt': now_iso()}


class SnapshotCache:
    """TTL cache with single-flight refresh and stale-while-revalidate."""

    def __init__(self, name: str, ttl: float, compute) -> None:
        self.name = name
        self.ttl = ttl
        self.compute = compute
        self._lock = threading.Lock()
        self._refresh_lock = threading.Lock()
        self._refreshing = False
        self._at = 0.0
        self._value: dict | None = None

    def _snapshot(self) -> tuple[float, dict | None]:
        with self._lock:
            return self._at, self._value

    def _compute_and_store(self) -> dict:
        started = time.monotonic()
        value = self.compute()
        with self._lock:
            self._at = time.time()
            self._value = value
        log(f'{self.name} refreshed in {time.monotonic() - started:.2f}s')
        return value

    def _refresh_background(self) -> None:
        with self._lock:
            if self._refreshing:
                return
            self._refreshing = True

        def worker() -> None:
            try:
                with self._refresh_lock:
                    at, value = self._snapshot()
                    if value is not None and time.time() - at < self.ttl:
                        return
                    self._compute_and_store()
            except Exception as error:  # noqa: BLE001 - worker must not die silently
                log(f'{self.name} background refresh failed: {type(error).__name__}: {error}')
            finally:
                with self._lock:
                    self._refreshing = False

        threading.Thread(target=worker, daemon=True).start()

    def get(self, *, refresh: bool = False) -> dict:
        requested_at = time.time()
        at, value = self._snapshot()
        if value is not None and not refresh:
            if requested_at - at >= self.ttl:
                self._refresh_background()
            return value
        if refresh and value is not None and at >= requested_at:
            return value
        with self._refresh_lock:
            at, value = self._snapshot()
            if value is not None:
                if not refresh and time.time() - at < self.ttl:
                    return value
                if refresh and at >= requested_at:
                    return value
            return self._compute_and_store()


TOKEN_SNAPSHOT = SnapshotCache('token-plan', TOKEN_CACHE_TTL, compute_token_plan_snapshot)
FREE_SNAPSHOT = SnapshotCache('free-tier', FREE_CACHE_TTL, compute_free_snapshot)


def quota_snapshot(refresh: bool = False) -> dict:
    results: dict[str, object] = {}

    def call(key: str, getter) -> None:
        try:
            results[key] = getter()
        except Exception as error:  # noqa: BLE001 - re-raised below
            results[key] = error

    threads = [
        threading.Thread(
            target=call,
            args=('token', lambda: TOKEN_SNAPSHOT.get(refresh=refresh)),
            daemon=True,
        ),
        threading.Thread(
            target=call,
            args=('free', lambda: FREE_SNAPSHOT.get(refresh=refresh)),
            daemon=True,
        ),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    token = results.get('token')
    free = results.get('free')
    if isinstance(token, Exception):
        raise token
    if isinstance(free, Exception):
        raise free
    return {
        'accounts': token['accounts'],
        'free_accounts': free['accounts'],
        'fetchedAt': now_iso(),
    }


def bl_config_list() -> dict:
    if not cli_available():
        raise RuntimeError('bl binary not available')
    values = run_bl_json(
        ['config', 'list', '--output', 'json'],
        timeout=min(BL_TIMEOUT_SECONDS, 8),
    )
    payload = next(
        (
            value
            for value in values
            if isinstance(value, dict) and isinstance(value.get('profiles'), list)
        ),
        None,
    )
    if payload is None:
        raise RuntimeError('bl config list returned no profiles')
    return {'active': payload.get('active_config'), 'profiles': payload.get('profiles')}


def allowed_read_only_args(args: list[str]) -> bool:
    if not args or not all(isinstance(arg, str) for arg in args):
        return False
    if any(arg == '--config' or arg.startswith('--config=') for arg in args):
        return False
    head = args[0]
    if head == 'config':
        return len(args) >= 2 and args[1] == 'list'
    if head == 'auth':
        return len(args) >= 2 and args[1] == 'status'
    if head == 'usage':
        return len(args) >= 2 and args[1] in _READ_ONLY_USAGE
    if head == 'benefit':
        if len(args) < 2 or args[1] != 'free-tier':
            return False
        if len(args) >= 3 and args[2] == 'free-quota-only':
            return False
        return True
    if head == 'skill':
        return len(args) >= 2 and args[1] in ('list', 'get', 'search')
    return False


def resolve_profile(account: object) -> str | None:
    if account in (None, ''):
        return None
    name = str(account)
    for entry in read_accounts():
        if entry['name'] == name:
            if entry.get('profile'):
                return entry['profile']
            raise RuntimeError(f'account {name!r} has no CLI profile')
    try:
        info = bl_config_list()
    except Exception:
        info = {'profiles': []}
    if name in info.get('profiles', []):
        return name
    raise RuntimeError(f'unknown account or profile: {name}')


def skill_root() -> str:
    return os.path.realpath(SKILLS_DIR)


def parse_skill_front_matter(text: str) -> tuple[str | None, str | None, str | None]:
    name = None
    description = None
    version = None
    lines = text.splitlines()
    if not lines or lines[0].strip() != '---':
        return name, description, version
    end = None
    for index in range(1, len(lines)):
        if lines[index].strip() == '---':
            end = index
            break
    if end is None:
        return name, description, version
    front = lines[1:end]
    index = 0
    while index < len(front):
        match = re.match(r'^([A-Za-z0-9_-]+):\s*(.*)$', front[index])
        if not match:
            index += 1
            continue
        key, value = match.group(1), match.group(2).strip()
        if key == 'name':
            name = value.strip('"\'')
        elif key == 'description':
            if value in ('', '>', '>-', '|', '|-'):
                parts = []
                index += 1
                while index < len(front) and (
                    front[index].startswith(' ') or front[index].startswith('\t')
                ):
                    parts.append(front[index].strip())
                    index += 1
                joiner = ' ' if value.startswith('>') else '\n'
                description = joiner.join(part for part in parts if part)
                continue
            description = value.strip('"\'')
        elif key == 'metadata':
            index += 1
            while index < len(front) and (
                front[index].startswith(' ') or front[index].startswith('\t')
            ):
                nested = re.match(r'^\s+version:\s*(.+)$', front[index])
                if nested:
                    version = nested.group(1).strip().strip('"\'')
                index += 1
            continue
        index += 1
    return name, description, version


def list_skills() -> list[dict]:
    root = skill_root()
    try:
        entries = sorted(os.listdir(root))
    except OSError:
        return []
    skills = []
    for name in entries:
        directory = os.path.join(root, name)
        skill_md = os.path.join(directory, 'SKILL.md')
        if not os.path.isdir(directory) or not os.path.isfile(skill_md):
            continue
        try:
            with open(skill_md, encoding='utf-8', errors='replace') as handle:
                head = handle.read(8192)
        except OSError:
            continue
        parsed_name, description, version = parse_skill_front_matter(head)
        skills.append(
            {
                'name': name,
                'description': description or '',
                'version': version,
            }
        )
    return skills


def skill_directory(name: str) -> str:
    if not name or '/' in name or '\\' in name or name in ('.', '..'):
        raise RuntimeError('invalid skill name')
    root = skill_root()
    directory = os.path.realpath(os.path.join(root, name))
    if os.path.dirname(directory) != root or not os.path.isdir(directory):
        raise FileNotFoundError(name)
    return directory


def skill_detail(name: str) -> dict:
    directory = skill_directory(name)
    skill_md = os.path.join(directory, 'SKILL.md')
    try:
        with open(skill_md, encoding='utf-8', errors='replace') as handle:
            content = handle.read()
    except OSError:
        raise FileNotFoundError(name) from None
    _, description, version = parse_skill_front_matter(content)
    files = []
    for base, dirs, filenames in os.walk(directory):
        dirs[:] = sorted(d for d in dirs if d != '__pycache__')
        for filename in sorted(filenames):
            full = os.path.join(base, filename)
            relative = os.path.relpath(full, directory)
            try:
                size = os.path.getsize(full)
            except OSError:
                continue
            files.append({'path': relative, 'size': size})
    return {
        'name': name,
        'description': description or '',
        'version': version,
        'files': files,
        'content': content,
    }


def skill_file_bytes(name: str, relative: str) -> tuple[bytes, str]:
    directory = skill_directory(name)
    full = os.path.realpath(os.path.join(directory, relative))
    if not full.startswith(directory + os.sep) or not os.path.isfile(full):
        raise FileNotFoundError(relative)
    with open(full, 'rb') as handle:
        data = handle.read()
    lower = full.lower()
    if lower.endswith('.md'):
        ctype = 'text/markdown; charset=utf-8'
    elif lower.endswith(('.json', '.yaml', '.yml', '.txt', '.py', '.sh', '.js', '.mjs', '.ts', '.toml')):
        ctype = 'text/plain; charset=utf-8'
    else:
        ctype = 'application/octet-stream'
    return data, ctype


class Handler(BaseHTTPRequestHandler):
    server_version = 'qwen-cli/1.0'
    protocol_version = 'HTTP/1.1'

    def respond(self, status: int, payload: object) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header('content-type', 'application/json; charset=utf-8')
        self.send_header('content-length', str(len(body)))
        self.send_header('cache-control', 'no-store')
        self.end_headers()
        self.wfile.write(body)

    def respond_bytes(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header('content-type', content_type)
        self.send_header('content-length', str(len(body)))
        self.send_header('cache-control', 'no-store')
        self.end_headers()
        self.wfile.write(body)

    def parse_query(self, query: str) -> tuple[str | None, bool]:
        values = urllib.parse.parse_qs(query)
        account = (values.get('account') or [''])[0] or None
        refresh = (values.get('refresh') or [''])[0] == '1'
        return account, refresh

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
        split = urllib.parse.urlsplit(self.path)
        path = split.path
        account, refresh = self.parse_query(split.query)
        try:
            if path == '/healthz':
                try:
                    accounts = read_accounts()
                    accounts_error = None
                except Exception as error:  # noqa: BLE001
                    accounts = []
                    accounts_error = f'{type(error).__name__}: {error}'
                self.respond(
                    200,
                    {
                        'ok': True,
                        'cli': cli_available(),
                        'accounts': len(accounts),
                        'skills': len(list_skills()),
                        'accounts_error': accounts_error,
                    },
                )
                return
            if path == '/accounts':
                self.respond(
                    200,
                    {
                        'accounts': [
                            {
                                'name': entry['name'],
                                'label': entry['label'],
                                'profile': entry['profile'],
                                'cookie': bool(entry['cookie']),
                                'console': entry['cookie']['console'] if entry['cookie'] else None,
                                'tokenPlan': entry['tokenPlan'],
                                'freeTier': entry['freeTier'],
                            }
                            for entry in read_accounts()
                        ]
                    },
                )
                return
            if path in ('/quota/token-plan', '/quota/free'):
                snapshot = (
                    TOKEN_SNAPSHOT.get(refresh=refresh)
                    if path == '/quota/token-plan'
                    else FREE_SNAPSHOT.get(refresh=refresh)
                )
                entries = snapshot['accounts']
                if account:
                    entry = next(
                        (item for item in entries if item.get('account') == account), None
                    )
                    if entry is None:
                        matches = [a for a in read_accounts() if a['name'] == account]
                        if not matches:
                            self.respond(404, {'error': 'unknown account'})
                            return
                        configured = matches[0]
                        if path == '/quota/token-plan':
                            entry = read_token_plan_account(configured)
                        elif configured.get('profile'):
                            try:
                                entry = cli_free_reading(configured['profile'], account)
                            except Exception as error:  # noqa: BLE001
                                entry = {
                                    'account': account,
                                    'status': 'failed',
                                    'reason': f'{type(error).__name__}: {str(error)[:140]}',
                                }
                        else:
                            entry = {
                                'account': account,
                                'status': 'failed',
                                'reason': 'no profile configured',
                            }
                    self.respond(
                        200,
                        {'accounts': [entry], 'fetchedAt': snapshot.get('fetchedAt')},
                    )
                    return
                self.respond(200, snapshot)
                return
            if path == '/bl/accounts':
                self.respond(200, bl_config_list())
                return
            if path == '/skills':
                self.respond(200, {'skills': list_skills()})
                return
            if path.startswith('/skills/'):
                rest = path[len('/skills/') :]
                parts = [urllib.parse.unquote(part) for part in rest.split('/')]
                if len(parts) == 1:
                    self.respond(200, skill_detail(parts[0]))
                    return
                if len(parts) >= 3 and parts[1] == 'files':
                    relative = '/'.join(parts[2:])
                    data, ctype = skill_file_bytes(parts[0], relative)
                    self.respond_bytes(200, data, ctype)
                    return
            self.respond(404, {'error': 'not found'})
        except FileNotFoundError:
            self.respond(404, {'error': 'not found'})
        except Exception as error:  # noqa: BLE001 - report a short reason only
            log(f'GET {path} failed: {type(error).__name__}: {error}')
            self.respond(500, {'error': f'{type(error).__name__}: {str(error)[:160]}'})

    def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
        split = urllib.parse.urlsplit(self.path)
        path = split.path
        _, refresh = self.parse_query(split.query)
        length = int(self.headers.get('content-length') or 0)
        raw = self.rfile.read(length) if length else b''
        try:
            if path == '/quota/qwen':
                try:
                    snapshot = quota_snapshot(refresh=refresh)
                except Exception as error:  # noqa: BLE001 - 503 lets callers retry
                    log(f'quota snapshot failed: {type(error).__name__}: {error}')
                    self.respond(
                        503,
                        {'error': f'{type(error).__name__}: {str(error)[:160]}'},
                    )
                    return
                self.respond(200, snapshot)
                return
            if path == '/bl/exec':
                try:
                    body = json.loads(raw) if raw else {}
                except ValueError:
                    self.respond(400, {'error': 'invalid JSON body'})
                    return
                if not isinstance(body, dict):
                    self.respond(400, {'error': 'body must be a JSON object'})
                    return
                args = body.get('args')
                if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
                    self.respond(400, {'error': 'args must be a list of strings'})
                    return
                if not allowed_read_only_args(args):
                    self.respond(403, {'error': 'command not allowed (read-only allowlist)'})
                    return
                try:
                    profile = resolve_profile(body.get('account'))
                except RuntimeError as error:
                    self.respond(400, {'error': str(error)})
                    return
                try:
                    timeout = float(body.get('timeout', EXEC_DEFAULT_TIMEOUT))
                except (TypeError, ValueError):
                    timeout = EXEC_DEFAULT_TIMEOUT
                timeout = max(1.0, min(EXEC_MAX_TIMEOUT, timeout))
                try:
                    completed = run_bl(args, profile=profile, timeout=timeout)
                except subprocess.TimeoutExpired:
                    self.respond(504, {'error': 'bl command timed out', 'timeout': timeout})
                    return
                except Exception as error:  # noqa: BLE001
                    self.respond(502, {'error': f'{type(error).__name__}: {str(error)[:160]}'})
                    return
                self.respond(
                    200,
                    {
                        'exitCode': completed.returncode,
                        'stdout': completed.stdout,
                        'stderr': completed.stderr,
                    },
                )
                return
            self.respond(404, {'error': 'not found'})
        except Exception as error:  # noqa: BLE001 - report a short reason only
            log(f'POST {path} failed: {type(error).__name__}: {error}')
            self.respond(500, {'error': f'{type(error).__name__}: {str(error)[:160]}'})

    def log_message(self, fmt: str, *args: object) -> None:
        log(f'{self.address_string()} {fmt % args}')


def main() -> int:
    server = ThreadingHTTPServer((BIND, PORT), Handler)
    server.daemon_threads = True
    log(f'qwen-cli listening on http://{BIND}:{PORT}')

    def stop(_signum, _frame):
        # shutdown() waits for serve_forever to yield, so run it off-thread.
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
