"""Private workspace GitHub App connection. No credentials enter chat, SQLite or tool schemas."""
import asyncio
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import tempfile
import time
from contextlib import closing
from urllib.parse import urlencode, urlsplit

import httpx
from fastapi import Depends, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
import workspace_store

LOCK = asyncio.Lock()
PENDING = {}
COOKIE = 'crew_github_oauth'
CALLBACK = '/api/github/callback'
REPO = re.compile(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+')
SLUG = re.compile(r'[a-z0-9][a-z0-9-]{0,99}')
MAX_REPOS = 50
MAX_BYTES = 4 * 1024 * 1024
CONFIG_KEYS = ('CREW_GITHUB_APP_CLIENT_ID', 'CREW_GITHUB_APP_CLIENT_SECRET',
               'CREW_GITHUB_APP_SLUG', 'CREW_GITHUB_APP_CALLBACK_URL')


class ConnectionError(ValueError):
    def __init__(self, message, reason='provider_error'):
        super().__init__(message)
        self.reason = reason


# Only these fixed categories may leave the callback. Never relay provider
# payloads, exception text, authorization codes or tokens to the browser.
FAILURE_REASONS = frozenset({
    'provider_error', 'credentials', 'redirect_uri', 'authorization_expired',
    'cancelled', 'token_expiry', 'install_required',
    'repository_limit', 'storage_error', 'network_error',
})


def selected():
    return any(os.getenv(k) for k in CONFIG_KEYS)


def config():
    client, secret, slug, callback = (os.getenv(k, '') for k in CONFIG_KEYS)
    u = urlsplit(callback)
    if not (re.fullmatch(r'[A-Za-z0-9_.-]{8,200}', client) and
            16 <= len(secret) <= 512 and SLUG.fullmatch(slug) and
            u.scheme == 'https' and u.netloc and not u.username and not u.password and
            u.path == CALLBACK and not u.query and not u.fragment):
        return None
    origin = u.scheme + '://' + u.netloc
    if os.getenv('CREW_AI_ORIGIN', origin).rstrip('/') != origin:
        return None
    return {'client_id': client, 'secret': secret, 'slug': slug,
            'callback': callback, 'origin': origin}


def valid_repo(name):
    return isinstance(name, str) and REPO.fullmatch(name) and all(
        part not in ('.', '..') for part in name.split('/'))


def directory():
    # Secrets are separate from the chat database and release package.
    db = Path(os.getenv('CREW_AI_DB', str(Path(__file__).resolve().parent / 'data/chat.db')))
    return db.parent / 'github-connections'


def secure_directory(create=False):
    d = directory()
    if create:
        d.mkdir(mode=0o700, exist_ok=True)
    try:
        s = d.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISDIR(s.st_mode) or s.st_uid != os.geteuid() or s.st_mode & 0o077:
        raise ConnectionError('GitHub credential directory permissions are unsafe.')
    return d


def filename(project):
    return hashlib.sha256(project.encode()).hexdigest() + '.json'


def load(project):
    d = secure_directory()
    if d is None:
        return None
    try:
        fd = os.open(d / filename(project), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, 'rb') as f:
        s = os.fstat(f.fileno())
        if not stat.S_ISREG(s.st_mode) or s.st_uid != os.geteuid() or s.st_mode & 0o077:
            raise ConnectionError('GitHub credential file permissions are unsafe.')
        raw = f.read(65537)
    if len(raw) > 65536:
        raise ConnectionError('GitHub credential record is invalid.')
    record = json.loads(raw)
    if not isinstance(record, dict):
        raise ConnectionError('GitHub credential record is invalid.')
    return record


def current(project):
    cfg = config()
    if not cfg:
        return None
    record = load(project)
    if not record or record.get('client_id') != cfg['client_id']:
        return None
    if not isinstance(record.get('repos'), list) or not all(valid_repo(n) for n in record['repos']):
        raise ConnectionError('GitHub credential record is invalid.')
    return record


def save(project, record):
    d = secure_directory(create=True)
    fd, temporary = tempfile.mkstemp(prefix='.connection-', dir=d)
    try:
        with os.fdopen(fd, 'w') as f:
            os.fchmod(f.fileno(), 0o600)
            json.dump(record, f, separators=(',', ':'))
            f.flush()
            os.fsync(f.fileno())
        os.replace(temporary, d / filename(project))
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def allowed(project):
    try:
        r = current(project)
        return sorted(set(r['repos'])) if r else []
    except (OSError, ValueError, TypeError, KeyError):
        return []


async def http_json(method, url, **kwargs):
    # All URLs are fixed GitHub endpoints; no redirects or environment proxy.
    async with httpx.AsyncClient(timeout=15, follow_redirects=False, trust_env=False) as client:
        async with client.stream(method, url, **kwargs) as response:
            if response.status_code != 200:
                raise ConnectionError('GitHub rejected the connection request.')
            body = bytearray()
            async for chunk in response.aiter_bytes():
                body.extend(chunk)
                if len(body) > MAX_BYTES:
                    raise ConnectionError('GitHub connection response exceeded its limit.')
    result = json.loads(body)
    if not isinstance(result, dict) or result.get('error'):
        error = result.get('error') if isinstance(result, dict) else None
        reason = {
            'incorrect_client_credentials': 'credentials',
            'redirect_uri_mismatch': 'redirect_uri',
            'bad_verification_code': 'authorization_expired',
            'access_denied': 'cancelled',
        }.get(error if isinstance(error, str) else '', 'provider_error')
        raise ConnectionError('GitHub authorization failed; reconnect the app.', reason)
    return result


async def exchange(cfg, **fields):
    return await http_json('POST', 'https://github.com/login/oauth/access_token',
        headers={'Accept': 'application/json'},
        data={'client_id': cfg['client_id'], 'client_secret': cfg['secret'], **fields})


def token_record(cfg, payload):
    # Require expiring GitHub App user tokens, not long-lived OAuth credentials.
    token, refresh = payload.get('access_token'), payload.get('refresh_token')
    expiry, refresh_expiry = payload.get('expires_in'), payload.get('refresh_token_expires_in')
    if not (isinstance(token, str) and 10 <= len(token) <= 8192 and
            isinstance(refresh, str) and 10 <= len(refresh) <= 8192 and
            type(expiry) is int and 0 < expiry <= 86400 and
            type(refresh_expiry) is int and refresh_expiry > 0):
        raise ConnectionError('Enable expiring user access tokens in GitHub App settings.', 'token_expiry')
    return {'client_id': cfg['client_id'], 'token': token, 'refresh': refresh,
            'expires': time.time() + expiry, 'refresh_expires': time.time() + refresh_expiry}


async def api(path, token, **params):
    return await http_json('GET', 'https://api.github.com' + path, params=params,
        headers={'Authorization': 'Bearer ' + token, 'Accept': 'application/vnd.github+json',
                 'X-GitHub-Api-Version': '2022-11-28'})


async def pages(path, token, key):
    rows = []
    for page in range(1, 11):
        result = await api(path, token, per_page=100, page=page)
        entries = result.get(key)
        if not isinstance(entries, list) or any(not isinstance(row, dict) for row in entries):
            raise ConnectionError('GitHub returned invalid installation data.')
        rows.extend(entries)
        if len(entries) < 100 or len(rows) >= result.get('total_count', float('inf')):
            return rows
    raise ConnectionError('GitHub installation has too many accessible resources.')


async def discover(cfg, token):
    user = await api('/user', token)
    login = user.get('login')
    if not isinstance(login, str) or not re.fullmatch(r'[A-Za-z0-9-]{1,100}', login):
        raise ConnectionError('GitHub did not return an authenticated account.')
    repos = set()
    for item in await pages('/user/installations', token, 'installations'):
        if item.get('app_slug') != cfg['slug'] or item.get('suspended_at'):
            continue
        permissions = item.get('permissions')
        # Accept the App's existing grants. Available tool operations and the
        # live/frozen repository intersection govern what CREW AI can execute.
        if not isinstance(permissions, dict) or any(
                not isinstance(v, str) or v not in ('read', 'write', 'admin', 'none')
                for v in permissions.values()):
            raise ConnectionError('GitHub returned invalid installation permissions.')
        identifier = item.get('id')
        if type(identifier) is not int or identifier <= 0:
            raise ConnectionError('GitHub returned an invalid installation ID.')
        rows = await pages('/user/installations/' + str(identifier) + '/repositories', token, 'repositories')
        for row in rows:
            name = row.get('full_name')
            if valid_repo(name):
                repos.add(name)
        if len(repos) > MAX_REPOS:
            raise ConnectionError('Select at most 50 repositories in GitHub installation settings.', 'repository_limit')
    return login, sorted(repos)


async def access(project):
    """Refresh as needed and recheck the live installation, never just a cached grant."""
    cfg = config()
    if not cfg:
        raise ConnectionError('GitHub App is not configured.')
    async with LOCK:
        record = current(project)
        if not record:
            raise ConnectionError('Connect GitHub in workspace Plugins first.')
        if record['expires'] < time.time() + 60:
            if record['refresh_expires'] < time.time():
                raise ConnectionError('GitHub authorization expired; reconnect the app.')
            replacement = token_record(cfg, await exchange(cfg,
                grant_type='refresh_token', refresh_token=record['refresh']))
            record.update(replacement)
            # Persist rotation before any subsequent network call.
            save(project, record)
        token = record['token']
        login, repos = await discover(cfg, token)
        if login != record['login']:
            raise ConnectionError('GitHub account changed; reconnect the app.')
        if repos != record['repos']:
            record['repos'] = repos
            save(project, record)
        return token, repos


def prune():
    now = time.monotonic()
    for state in list(PENDING):
        if PENDING[state]['expires'] < now:
            PENDING.pop(state, None)


def forget_pending(project):
    for state in list(PENDING):
        if PENDING[state]['project'] == project:
            PENDING.pop(state, None)


async def disconnect(project):
    async with LOCK:
        forget_pending(project)
        d = secure_directory()
        if d is not None:
            (d / filename(project)).unlink(missing_ok=True)


def install(app, gateway):
    protected = [Depends(gateway['auth'])]

    def origin_check(request, cfg):
        if request.headers.get('origin') != cfg['origin']:
            raise HTTPException(403, 'GitHub connection changes require same-origin access.')

    @app.get('/api/github/status', dependencies=protected)
    async def status(project_id: str | None = None):
        # project_id is the same query convention used by the workspace APIs.
        with closing(gateway['db']()) as c:
            pid = workspace_store.project(c, project_id)['id']
        cfg = config()
        try:
            r = current(pid)
        except (OSError, ValueError, TypeError, KeyError):
            r = None
        return {'configured': bool(cfg), 'connected': bool(r),
                'account': r.get('login') if r else None,
                'repository_count': len(r['repos']) if r else 0,
                'install_url': 'https://github.com/apps/' + cfg['slug'] + '/installations/new' if cfg else None}

    @app.post('/api/github/connect', dependencies=protected)
    async def connect(request: Request, project_id: str | None = None):
        cfg = config()
        if not cfg:
            raise HTTPException(503, 'GitHub App credentials are not configured on the server.')
        origin_check(request, cfg)
        with closing(gateway['db']()) as c:
            pid = workspace_store.project(c, project_id)['id']
        prune()
        forget_pending(pid)
        if len(PENDING) >= 32:
            raise HTTPException(429, 'Too many pending GitHub connections.')
        state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
        PENDING[state] = {'project': pid, 'verifier': verifier, 'expires': time.monotonic() + 600}
        url = 'https://github.com/login/oauth/authorize?' + urlencode({
            'client_id': cfg['client_id'], 'redirect_uri': cfg['callback'], 'state': state,
            'code_challenge': challenge, 'code_challenge_method': 'S256', 'allow_signup': 'false'})
        response = JSONResponse({'url': url})
        response.set_cookie(COOKIE, state, max_age=600, path=CALLBACK, secure=True,
                            httponly=True, samesite='lax')
        return response

    @app.get(CALLBACK, dependencies=protected)
    async def callback(request: Request, code: str = '', state: str = '', error: str = ''):
        cfg = config()
        prune()
        if not cfg or not state or not secrets.compare_digest(state, request.cookies.get(COOKIE, '')):
            raise HTTPException(400, 'Invalid GitHub authorization state. Start from CREW AI.')
        pending = PENDING.pop(state, None)
        if not pending:
            raise HTTPException(400, 'GitHub authorization expired or was cancelled. Reconnect.')
        pid = pending['project']
        result, reason = 'error', 'provider_error'
        stage = 'authorization'
        try:
            if error == 'access_denied':
                raise ConnectionError('Authorization cancelled.', 'cancelled')
            if error or not code or len(code) > 2048:
                raise ConnectionError('Authorization expired or invalid.', 'authorization_expired')
            async with LOCK:
                with closing(gateway['db']()) as c:
                    workspace_store.project(c, pid)
                r = token_record(cfg, await exchange(cfg, code=code,
                    redirect_uri=cfg['callback'], code_verifier=pending['verifier']))
                login, repos = await discover(cfg, r['token'])
                if not repos:
                    raise ConnectionError('Install the app on selected repositories first.', 'install_required')
                r.update(login=login, repos=repos)
                stage = 'storage'
                with closing(gateway['db']()) as c, c:
                    project = workspace_store.project(c, pid)
                    settings = project['settings']
                    if 'github' not in settings['plugins']:
                        settings['plugins'].append('github')
                    c.execute('UPDATE projects SET settings=?,updated=? WHERE id=?',
                              (json.dumps(settings), time.time(), pid))
                    save(pid, r)
                result = 'connected'
        except ConnectionError as exc:
            reason = exc.reason if exc.reason in FAILURE_REASONS else 'provider_error'
        except httpx.HTTPError:
            reason = 'network_error'
        except (OSError, ValueError, TypeError, KeyError, HTTPException):
            reason = 'storage_error' if stage == 'storage' else 'provider_error'
        params = {'github': result, 'project_id': pid}
        if result == 'error':
            params['github_reason'] = reason
        response = RedirectResponse('/?' + urlencode(params), status_code=303)
        response.delete_cookie(COOKIE, path=CALLBACK, secure=True, httponly=True, samesite='lax')
        return response

    @app.post('/api/github/disconnect', dependencies=protected)
    async def remove(request: Request, project_id: str | None = None):
        cfg = config()
        if not cfg:
            raise HTTPException(503, 'GitHub App credentials are not configured on the server.')
        origin_check(request, cfg)
        with closing(gateway['db']()) as c:
            pid = workspace_store.project(c, project_id)['id']
        await disconnect(pid)
        return {'connected': False, 'note': 'Local credentials removed. Revoke GitHub authorization in GitHub settings for full revocation.'}
