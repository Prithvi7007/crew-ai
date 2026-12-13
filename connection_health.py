import asyncio
import copy
import time

import httpx
import betelgeuse_backend


class ConnectionHealth:
    def __init__(self, base_url: str, *, ttl: float = 5.0, timeout: float = 3.0,
                 clock=time.monotonic, wall_clock=time.time):
        self._base_url = base_url.rstrip('/') + '/api/tags'
        self._ttl = ttl
        self._timeout = timeout
        self._clock = clock
        self._wall_clock = wall_clock
        self._lock = asyncio.Lock()
        self._cache = None
        self._cache_time = 0.0
        self._last_success_at = None

    async def snapshot(self):
        """Return a fresh independent dict describing upstream connectivity."""
        if self._cache is not None and (self._clock() - self._cache_time) < self._ttl:
            return copy.deepcopy(self._cache)

        async with self._lock:
            # Double-check after acquiring lock (coalescing)
            if self._cache is not None and (self._clock() - self._cache_time) < self._ttl:
                return copy.deepcopy(self._cache)

            result = await self._probe()
            if result['state'] in ('ready', 'empty'):
                self._last_success_at = result['checked_at']
                result['last_success_at'] = self._last_success_at
            self._cache = result
            self._cache_time = self._clock()

            return copy.deepcopy(result)

    async def _probe(self):
        checked_at = self._wall_clock()
        models = []

        try:
            async with asyncio.timeout(self._timeout):
                async with httpx.AsyncClient(
                    timeout=self._timeout, trust_env=False
                ) as client:
                    if betelgeuse_backend.enabled():
                        body = {'models': await betelgeuse_backend.models(client)}
                    else:
                        response = await client.get(self._base_url)
                        response.raise_for_status()
                        body = response.json()
        except TimeoutError:
            return self._failure_result(checked_at, 'timeout')
        except httpx.TimeoutException:
            return self._failure_result(checked_at, 'timeout')
        except httpx.ConnectError:
            return self._failure_result(checked_at, 'connection_failed')
        except httpx.HTTPError:
            return self._failure_result(checked_at, 'http_error')
        except (KeyError, TypeError, ValueError, AttributeError):
            return self._failure_result(checked_at, 'invalid_response')

        # Validate schema
        if not isinstance(body, dict):
            return self._failure_result(checked_at, 'invalid_response')
        raw_models = body.get('models')
        if not isinstance(raw_models, list):
            return self._failure_result(checked_at, 'invalid_response')

        if len(raw_models) == 0:
            return {
                'state': 'empty',
                'reason': None,
                'checked_at': checked_at,
                'last_success_at': self._last_success_at,
                'models': [],
            }

        # Parse models
        for entry in raw_models:
            if not isinstance(entry, dict):
                return self._failure_result(checked_at, 'invalid_response')
            name = entry.get('name')
            if not isinstance(name, str) or not name:
                return self._failure_result(checked_at, 'invalid_response')
            size = entry.get('size')
            if not isinstance(size, int) or isinstance(size, bool) or size < 0:
                size = None
            models.append({'name': name, 'size': size})

        return {
            'state': 'ready',
            'reason': None,
            'checked_at': checked_at,
            'last_success_at': self._last_success_at,
            'models': models,
        }

    def _failure_result(self, checked_at, reason):
        return {
            'state': 'unavailable',
            'reason': reason,
            'checked_at': checked_at,
            'last_success_at': self._last_success_at,
            'models': [],
        }
