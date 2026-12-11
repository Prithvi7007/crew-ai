"""SearXNG search adapter. Result URLs are citations, never fetch targets."""
import datetime
import ipaddress
import re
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
            # Names are not resolved or fetched; this only filters displayed links.
            if not re.fullmatch(r'[a-z0-9.-]+', host):
                return None
        return urlunsplit((u.scheme, u.netloc, u.path, u.query, ''))
    except ValueError:
        return None


class SearchUnavailable(Exception):
    pass


async def search(endpoint, query, client=None):
    if not endpoint:
        raise SearchUnavailable('Web search is not configured on this server.')
    async def perform(c):
        try:
            async with c.stream('GET', endpoint.rstrip('/') + '/search',
                                params={'q': query, 'format': 'json'}) as response:
                response.raise_for_status()
                raw = bytearray()
                async for part in response.aiter_bytes():
                    raw.extend(part)
                    if len(raw) > 2 * 1024 * 1024:
                        raise SearchUnavailable('Search response exceeded server resources.')
            import json
            data = json.loads(raw)
            results = data['results']
            if not isinstance(results, list):
                raise ValueError()
            sources, seen = [], set()
            now = datetime.datetime.now(datetime.timezone.utc).isoformat()
            for item in results:
                if not isinstance(item, dict):
                    continue
                url = public_url(item.get('url'))
                if not url or url in seen:
                    continue
                seen.add(url)
                sources.append({'kind': 'web', 'name': str(item.get('title') or url)[:300],
                                'url': url, 'locator': 'search excerpt',
                                'text': str(item.get('content') or '')[:3000], 'retrieved': now})
                if len(sources) == 5:
                    break
            return sources
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            raise SearchUnavailable('Web search failed. Retry or turn Web search off.') from None
    if client is not None:
        return await perform(client)
    async with httpx.AsyncClient(timeout=20, trust_env=False, follow_redirects=False) as c:
        return await perform(c)
