"""Private SearXNG adapter: discover engines, select from observed health, retain real excerpts.

No engine list, priority table, result-count limit, retry count or fixed cooldown.
SearXNG owns upstream suspensions. The configured HTTP resource ceiling protects
the gateway; the model's context budget decides how much evidence is presented.
"""
import asyncio
import datetime
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
import hashlib
import ipaddress
import json
import os
import re
import time
from urllib.parse import urlsplit, urlunsplit

import httpx


def public_url(value):
    if not isinstance(value, str) or re.search(r'[\s\x00-\x1f\x7f]', value):
        return None
    try:
        u = urlsplit(value)
        if u.scheme not in ('http', 'https') or u.username or u.password or not u.hostname or u.port not in (None, 80, 443):
            return None
        host = u.hostname.casefold().rstrip('.')
        if '.' not in host or host.endswith(('.localhost', '.local', '.internal')):
            return None
        try:
            if not ipaddress.ip_address(host).is_global:
                return None
        except ValueError:
            if not re.fullmatch(r'[a-z0-9.-]+', host):
                return None
        return urlunsplit((u.scheme, u.netloc, u.path, u.query, ''))
    except ValueError:
        return None


class SearchUnavailable(Exception):
    def __init__(self, message, attempts=()):
        super().__init__(message)
        self.attempts = list(attempts)


class SearchResults(list):
    def __init__(self, items=(), attempts=()):
        super().__init__(items)
        self.attempts = list(attempts)


class BackendError(Exception):
    def __init__(self, status, retry_after=None):
        super().__init__(str(status))
        self.status = status
        self.retry_after = retry_after


@dataclass
class Observation:
    attempts: int = 0
    successes: int = 0
    elapsed: float = 0.0
    last_ok: bool | None = None

    def record(self, ok, elapsed):
        self.attempts += 1
        self.successes += int(ok)
        self.elapsed += elapsed
        self.last_ok = ok

    def rank(self):
        # Proven working engines, untested engines, failed engines. Within a
        # tier, prefer observed yield and latency, not a provider-name list.
        return (self.last_ok is True, self.last_ok is not False,
                self.successes / self.attempts if self.attempts else 0,
                -self.elapsed / self.attempts if self.attempts else 0)


def retry_deadline(value, now):
    if not value:
        return None
    try:
        seconds = int(value)
        return now + max(0, seconds)
    except ValueError:
        try:
            return max(now, parsedate_to_datetime(value).timestamp())
        except (ValueError, TypeError, OverflowError):
            return None


def engine_catalog(config):
    rows = config.get('engines')
    if not isinstance(rows, list):
        return None  # legacy SearXNG-compatible gateway without discovery
    engines = {}
    for row in rows:
        if not isinstance(row, dict) or row.get('enabled') is not True:
            continue
        name = row.get('name')
        categories = row.get('categories')
        if (isinstance(name, str) and name.strip() and not re.search(r'[,\x00-\x1f\x7f]', name)
                and isinstance(categories, list)):
            engines[name] = frozenset(c.casefold() for c in categories if isinstance(c, str) and c.strip())
    return engines


def category_order(engines, query, category):
    available = set().union(*engines.values()) if engines else set()
    requested = category.casefold().strip() if isinstance(category, str) else ''
    if requested not in available:
        words = set(re.findall(r'\w+', query.casefold()))
        matches = [c for c in available if c != 'general' and set(re.findall(r'\w+', c)) <= words
                   and re.findall(r'\w+', c)]
        requested = max(matches, key=lambda c: (len(c.split()), len(c), c), default='')
    if not requested and 'general' in available:
        requested = 'general'
    # Prefer an intent-matching category, then the discovered general
    # category. If no general category exists, use the available catalog.
    preferred = {name for name, cats in engines.items() if requested in cats}
    broad = {name for name, cats in engines.items() if 'general' in cats}
    eligible = preferred | broad or set(engines)
    return eligible, preferred, requested


def sources_from(data, engine=None):
    rows = data.get('results')
    if not isinstance(rows, list):
        raise BackendError('malformed_results')
    sources, seen = [], set()
    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
    for item in rows:
        if not isinstance(item, dict):
            continue
        url = public_url(item.get('url'))
        content = item.get('content')
        if not url or url in seen or not isinstance(content, str) or not content.strip():
            continue
        seen.add(url)
        origins = item.get('engines')
        origins = [v for v in origins if isinstance(v, str)] if isinstance(origins, (list, tuple)) else []
        if engine and engine not in origins:
            origins.append(engine)
        source = {'kind':'web', 'name':str(item.get('title') or url), 'url':url,
                  'locator':'search excerpt', 'text':content, 'retrieved':now}
        if origins:
            source['search_engines'] = list(dict.fromkeys(origins))
        sources.append(source)
    return sources


def fit_sources(sources, context_bytes):
    if context_bytes is None:
        return sources
    # Fill the actual serialized evidence budget in returned relevance order.
    # A source that does not fit can contribute a literal Unicode-safe excerpt.
    if context_bytes <= 0:
        return []
    used = 2
    out = []
    for source in sources:
        base = {**source, 'text':''}
        overhead = len(json.dumps(base, ensure_ascii=False).encode()) + 2
        allowance = context_bytes - used - overhead
        if allowance <= 0:
            continue
        text = source['text']
        lo, hi = 0, len(text)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if len(json.dumps(text[:mid], ensure_ascii=False).encode()) - 2 <= allowance:
                lo = mid
            else:
                hi = mid - 1
        if text[:lo].strip():
            row = {**source, 'text':text[:lo]}
            out.append(row)
            used += len(json.dumps(row, ensure_ascii=False).encode()) + 2
    return out


def engine_error(data, engine):
    for row in data.get('unresponsive_engines') or []:
        if isinstance(row, (tuple, list)) and len(row) >= 2 and row[0] == engine:
            msg = str(row[1]).casefold()
            if 'suspend' in msg:
                return 'suspended'
            if 'too many' in msg or '429' in msg or 'rate limit' in msg:
                return 'rate_limited'
            if 'captcha' in msg or 'denied' in msg or '403' in msg:
                return 'blocked'
            return 'engine_error'
    return 'no_usable_excerpt'


class AdaptiveSearch:
    def __init__(self, endpoint):
        self.endpoint = endpoint.rstrip('/')
        self.health = {}
        self.retry_at = None

    async def request(self, client, path, params=None):
        # Transport/storage protections, not a limit on tool rounds or engine
        # count. External upstream timeouts and suspension stay with SearXNG.
        timeout = float(os.getenv('CREW_SEARCH_REQUEST_TIMEOUT','20'))
        if timeout <= 0:
            raise SearchUnavailable('Search transport deadline must be positive.')
        try:
            async with asyncio.timeout(timeout):
                async with client.stream('GET', self.endpoint + path, params=params) as response:
                    if response.status_code >= 400:
                        raise BackendError(response.status_code, response.headers.get('Retry-After'))
                    response.raise_for_status()
                    raw = bytearray()
                    async for part in response.aiter_bytes():
                        raw.extend(part)
                        if len(raw) > 2 * 1024 * 1024:
                            raise SearchUnavailable('Search response exceeded server resources.')
            data = json.loads(raw)
            if not isinstance(data, dict):
                raise ValueError()
            return data
        except (httpx.HTTPError, TimeoutError, ValueError, TypeError):
            raise BackendError('transport_or_invalid_response') from None

    def mark_backend(self, error):
        if error.status == 429:
            self.retry_at = retry_deadline(error.retry_after, time.time())
            return 'Search endpoint is rate limited; respect the provider retry policy.'
        return 'Web search failed. Search provider unavailable.'

    async def execute(self, client, query, *, category=None, context_bytes=None):
        if self.retry_at is not None and time.time() < self.retry_at:
            raise SearchUnavailable('Search endpoint is rate limited until its retry deadline.')
        attempts = []
        try:
            config = await self.request(client, '/config')
            engines = engine_catalog(config)
        except BackendError as error:
            if error.status not in (404, 405):
                raise SearchUnavailable(self.mark_backend(error)) from None
            engines = None
        if engines is None:
            # Compatibility with existing SearXNG-compatible endpoints lacking
            # discovery; do not pretend a default search selected an engine.
            try:
                data = await self.request(client, '/search', {'q':query,'format':'json'})
                result = fit_sources(sources_from(data), context_bytes)
                attempts.append({'status':'returned' if result else 'no_usable_excerpt','engine':None,'sources':len(result)})
                return SearchResults(result, attempts)
            except BackendError as error:
                raise SearchUnavailable(self.mark_backend(error), attempts) from None
        eligible, preferred, requested = category_order(engines, query, category)
        # Forget removed engines. No private queries or cross-account source
        # bodies are retained in health state.
        self.health = {name:value for name,value in self.health.items() if name in engines}
        pending = set(eligible)
        while pending:
            def rank(name):
                state = self.health.get(name, Observation())
                tie = hashlib.sha256((query+'\0'+name).encode()).digest()
                return (state.last_ok is not False, name in preferred, *state.rank(), tie)
            engine = max(pending, key=rank)
            pending.remove(engine)
            start = time.monotonic()
            try:
                data = await self.request(client, '/search', {'q':query,'format':'json','engines':engine})
                candidates = sources_from(data, engine)
                result = fit_sources(candidates, context_bytes)
                if candidates and not result:
                    attempts.append({'engine':engine,'status':'context_capacity','sources':0})
                    return SearchResults((),attempts)
                state = 'returned' if result else engine_error(data, engine)
            except BackendError as error:
                # Endpoint-wide HTTP failures must not be bypassed by changing
                # engine names. The SearXNG-reported per-engine errors above
                # are the only provider-specific fallback signal.
                attempts.append({'engine':engine,'status':'endpoint_error','sources':0})
                raise SearchUnavailable(self.mark_backend(error), attempts) from None
            except SearchUnavailable as error:
                attempts.append({'engine':engine,'status':'resource_exhausted','sources':0})
                raise SearchUnavailable(str(error), attempts) from None
            self.health.setdefault(engine, Observation()).record(bool(result), time.monotonic()-start)
            attempts.append({'engine':engine,'status':state,'sources':len(result)})
            if result:
                return SearchResults(result, attempts)
        return SearchResults((), attempts)


_routers = {}

async def search(endpoint, query, client=None, *, category=None, context_bytes=None, router=None):
    if not endpoint:
        raise SearchUnavailable('Web search is not configured on this server.')
    key = endpoint.rstrip('/')
    instance = router or _routers.setdefault(key, AdaptiveSearch(key))
    if instance.endpoint != key:
        raise SearchUnavailable('Search endpoint changed.')
    if client is not None:
        return await instance.execute(client, query, category=category, context_bytes=context_bytes)
    async with httpx.AsyncClient(trust_env=False, follow_redirects=False) as c:
        return await instance.execute(c, query, category=category, context_bytes=context_bytes)
