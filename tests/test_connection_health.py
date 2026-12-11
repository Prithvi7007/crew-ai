"""Independent public-interface checks for the local-model connection probe."""
import asyncio

import httpx
import pytest

from connection_health import ConnectionHealth


def transport(monkeypatch, handler):
    real = httpx.AsyncClient
    def create(**kwargs):
        assert kwargs['trust_env'] is False
        return real(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(httpx, 'AsyncClient', create)


def test_cache_coalesces_calls_copies_results_and_reports_current_success(monkeypatch):
    calls, clock = [], [0.0]
    async def handler(request):
        calls.append(request)
        await asyncio.sleep(0)
        assert str(request.url) == 'http://localhost:11434/api/tags'
        return httpx.Response(200, json={'models': [{'name': 'small', 'size': 9}, {'name': 'large', 'size': True}]})
    transport(monkeypatch, handler)
    async def scenario():
        health = ConnectionHealth('http://localhost:11434/', clock=lambda: clock[0], wall_clock=lambda: 100 + clock[0])
        snapshots = await asyncio.gather(*(health.snapshot() for _ in range(8)))
        assert len(calls) == 1
        assert snapshots[0]['state'] == 'ready'
        assert snapshots[0]['checked_at'] == snapshots[0]['last_success_at'] == 100
        assert snapshots[0]['models'] == [{'name': 'small', 'size': 9}, {'name': 'large', 'size': None}]
        snapshots[0]['models'][0]['name'] = 'poison'
        assert (await health.snapshot())['models'][0]['name'] == 'small'
        assert snapshots[1]['models'][0]['name'] == 'small'
        clock[0] = 6
        assert (await health.snapshot())['last_success_at'] == 106
        assert len(calls) == 2
    asyncio.run(scenario())


def test_empty_models_means_connected_and_success_survives_failure(monkeypatch):
    now = [0.0]
    def handler(request):
        if now[0] == 0:
            return httpx.Response(200, json={'models': []})
        raise httpx.ConnectError('PRIVATE_KEY_OR_HOST_MUST_NOT_LEAK', request=request)
    transport(monkeypatch, handler)
    async def scenario():
        health = ConnectionHealth('http://private.invalid', clock=lambda: now[0], wall_clock=lambda: 100 + now[0])
        before = await health.snapshot()
        assert before['state'] == 'empty' and before['last_success_at'] == 100
        now[0] = 6
        after = await health.snapshot()
        assert after == {'state': 'unavailable', 'reason': 'connection_failed', 'checked_at': 106,
                         'last_success_at': 100, 'models': []}
        assert 'PRIVATE' not in str(after) and 'invalid' not in str(after)
    asyncio.run(scenario())


@pytest.mark.parametrize('payload', [[], {}, {'models': None}, {'models': [None]},
    {'models': [{'name': ''}]}, {'models': [{'name': 42}]},
    {'models': [{'name': 'valid'}, {'wrong': 'entry'}]}])
def test_malformed_model_lists_are_not_reported_as_healthy(monkeypatch, payload):
    transport(monkeypatch, lambda request: httpx.Response(200, json=payload))
    result = asyncio.run(ConnectionHealth('http://localhost').snapshot())
    assert result['state'] == 'unavailable' and result['reason'] == 'invalid_response'
    assert result['models'] == [] and result['last_success_at'] is None


@pytest.mark.parametrize('case,reason', [('timeout', 'timeout'), ('http', 'http_error'),
                                      ('json', 'invalid_response')])
def test_failure_classification_and_failure_caching(monkeypatch, case, reason):
    calls = []
    def handler(request):
        calls.append(1)
        if case == 'timeout':
            raise httpx.ReadTimeout('private diagnostic', request=request)
        if case == 'http':
            return httpx.Response(503, text='private upstream output')
        return httpx.Response(200, text='not json')
    transport(monkeypatch, handler)
    async def scenario():
        health = ConnectionHealth('http://localhost')
        one, two = await health.snapshot(), await health.snapshot()
        assert one == two and len(calls) == 1
        assert one['state'] == 'unavailable' and one['reason'] == reason
        assert 'private' not in str(one)
    asyncio.run(scenario())


def test_overall_deadline_and_cancellation_do_not_poison_cache(monkeypatch):
    entered, blocked = asyncio.Event(), asyncio.Event()
    async def handler(request):
        entered.set()
        await blocked.wait()
        return httpx.Response(200, json={'models': []})
    transport(monkeypatch, handler)
    async def scenario():
        health = ConnectionHealth('http://localhost', timeout=0.02)
        task = asyncio.create_task(health.snapshot())
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert (await health.snapshot())['reason'] == 'timeout'
    asyncio.run(scenario())
