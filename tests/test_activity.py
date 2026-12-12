"""Exercise shared chat/development activity and cancellation through HTTP."""
import asyncio
import base64
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
from fastapi.testclient import TestClient

import app as a
from connection_health import ConnectionHealth


@pytest.fixture
def activity_client(tmp_path, monkeypatch):
    monkeypatch.setattr(a, 'DB', tmp_path / 'activity.db')
    monkeypatch.setattr(a, 'PASSWORD', 'activity-test-password')
    monkeypatch.setattr(a, 'ORIGIN', '')
    monkeypatch.setattr(a, 'lock', asyncio.Lock())
    monkeypatch.setattr(a, 'chat_requests', {}, raising=False)
    monkeypatch.setattr(a, 'health_probe', ConnectionHealth('http://fixture', ttl=0), raising=False)
    gate, started = asyncio.Event(), threading.Event()
    real = httpx.AsyncClient
    calls = []

    class SlowStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            started.set()
            yield b'{"message":{"content":"partial"},"done":false}\n'
            await gate.wait()
            yield b'{"done":true,"done_reason":"stop","eval_count":1,"eval_duration":1000000000}\n'

    def upstream(request):
        if request.url.path == '/api/tags':
            return httpx.Response(200, json={'models': [{'name': 'fixture-model', 'size': 9}]})
        if request.url.path == '/api/show':
            return httpx.Response(200, json={'model_info': {'general.architecture': 'fixture', 'fixture.context_length': 65536}})
        if request.url.path == '/api/ps':
            return httpx.Response(200, json={'models': [{'name': 'fixture-model', 'context_length': 65536}]})
        calls.append(json.loads(request.content))
        return httpx.Response(200, stream=SlowStream())

    monkeypatch.setattr(a.httpx, 'AsyncClient', lambda *args, **kwargs: real(transport=httpx.MockTransport(upstream)))
    with TestClient(a.app) as client:
        client.auth = (a.USERNAME, a.PASSWORD)
        yield client, gate, started, calls
        client.portal.call(gate.set)


def wait_for(read, predicate):
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        value = read()
        if predicate(value):
            return value
        time.sleep(0.01)
    pytest.fail('Expected activity transition did not occur: ' + str(value))


def enqueue(client, key):
    result = client.post('/api/dev/tasks', json={'request_id': key, 'model': 'fixture-model',
                                               'content': 'PRIVATE prompt ' + key, 'context':65536, 'output_tokens':8192})
    assert result.status_code == 202
    return result.json()['task_id']


def test_health_is_authenticated_sanitized_and_available_during_inference(activity_client):
    client, gate, started, calls = activity_client
    assert client.get('/api/health', auth=None).status_code == 401
    task = enqueue(client, 'first')
    assert started.wait(3)
    queued = enqueue(client, 'second')
    health = client.get('/api/health')
    assert health.status_code == 200
    data = health.json()
    assert data['gateway'] == 'online' and data['ollama']['state'] == 'ready'
    assert data['inference']['active']['id'] == task
    assert data['inference']['active']['kind'] == 'development'
    assert [row['id'] for row in data['inference']['queued']] == [queued]
    assert 'PRIVATE' not in health.text and 'response' not in health.text
    assert health.headers['cache-control'] == 'no-store'
    assert client.get('/api/conversations').status_code == 200
    assert client.post('/api/dev/tasks/' + queued + '/cancel').json()['state'] == 'cancelled'
    assert client.get('/api/health').json()['inference']['queued'] == []
    assert client.post('/api/dev/tasks/' + task + '/cancel').json()['state'] == 'cancelled'
    wait_for(lambda: client.get('/api/health').json(), lambda value: value['inference']['state'] == 'idle')
    assert client.get('/api/conversations').json() == []


def test_chat_waits_behind_development_and_can_be_cancelled_before_generation(activity_client):
    client, gate, started, calls = activity_client
    developer = enqueue(client, 'blocking')
    assert started.wait(3)
    with ThreadPoolExecutor() as pool:
        waiting = pool.submit(client.post, '/api/chat', json={'model': 'fixture-model', 'content': 'Do not execute'})
        health = wait_for(lambda: client.get('/api/health').json(),
                          lambda value: any(row['kind'] == 'chat' for row in value['inference']['queued']))
        chat = next(row for row in health['inference']['queued'] if row['kind'] == 'chat')
        assert client.post('/api/chat/' + chat['id'] + '/cancel', auth=None).status_code == 401
        assert client.post('/api/chat/' + chat['id'] + '/cancel', headers={'Origin': 'https://wrong.invalid'}).status_code == 403
        assert client.post('/api/chat/' + chat['id'] + '/cancel').status_code == 200
        events = [json.loads(line) for line in waiting.result(timeout=3).text.splitlines()]
        assert any(event['type'] == 'queued' for event in events)
        assert events[-1]['type'] == 'cancelled'
        assert len(calls) == 1 and client.get('/api/conversations').json() == []
    assert client.get('/api/dev/tasks/' + developer).json()['state'] == 'running'


def test_queued_chat_runs_after_release_and_active_cancel_releases_slot(activity_client):
    client, gate, started, calls = activity_client
    developer = enqueue(client, 'blocking')
    assert started.wait(3)
    with ThreadPoolExecutor() as pool:
        waiting = pool.submit(client.post, '/api/chat', json={'model': 'fixture-model', 'content': 'Run after dev'})
        wait_for(lambda: client.get('/api/health').json(), lambda value: bool(value['inference']['queued']))
        client.post('/api/dev/tasks/' + developer + '/cancel')
        health = wait_for(lambda: client.get('/api/health').json(),
                          lambda value: (value['inference']['active'] or {}).get('kind') == 'chat')
        active = health['inference']['active']
        assert client.post('/api/chat/' + active['id'] + '/cancel').status_code == 200
        events = [json.loads(line) for line in waiting.result(timeout=3).text.splitlines()]
        assert events[-1]['type'] == 'cancelled'
    assert client.get('/api/conversations').json() == []
    client.portal.call(gate.set)
    result = client.post('/api/chat', json={'model': 'fixture-model', 'content': 'Next request works'})
    assert json.loads(result.text.splitlines()[-1])['type'] == 'done'
    assert client.get('/api/health').json()['inference']['state'] == 'idle'
    assert len(client.get('/api/conversations').json()) == 1
    assert client.post('/api/chat/missing/cancel').status_code == 404


@pytest.mark.parametrize('phase', ['queued', 'delta'])
def test_cancel_during_blocked_http_send_cleans_up_the_inference_slot(activity_client, phase):
    client, gate, started, calls = activity_client
    blocked = threading.Event()
    async def request_with_slow_reader():
        payload = json.dumps({'model': 'fixture-model', 'content': 'Slow reader'}).encode()
        sent = False
        never = asyncio.Event()
        credentials = base64.b64encode((a.USERNAME + ':' + a.PASSWORD).encode())
        scope = {'type': 'http', 'asgi': {'version': '3.0', 'spec_version': '2.3'},
                 'http_version': '1.1', 'method': 'POST', 'scheme': 'http', 'path': '/api/chat',
                 'raw_path': b'/api/chat', 'query_string': b'', 'root_path': '',
                 'server': ('testserver', 80), 'client': ('127.0.0.1', 1),
                 'headers': [(b'authorization', b'Basic ' + credentials), (b'content-type', b'application/json')]}
        async def receive():
            nonlocal sent
            if not sent:
                sent = True
                return {'type': 'http.request', 'body': payload, 'more_body': False}
            await never.wait()
        async def send(message):
            if message['type'] == 'http.response.body' and ('"type": "' + phase + '"').encode() in message.get('body', b''):
                blocked.set()
                await never.wait()
        await a.app(scope, receive, send)
    request = client.portal.start_task_soon(request_with_slow_reader)
    try:
        assert blocked.wait(3)
        activity = client.get('/api/health').json()['inference']
        current = activity['active'] or activity['queued'][0]
        assert client.post('/api/chat/' + current['id'] + '/cancel').status_code == 200
        wait_for(lambda: client.get('/api/health').json(),
                 lambda value: value['inference']['state'] == 'idle' and not value['inference']['queued'])
        assert client.get('/api/conversations').json() == []
    finally:
        request.cancel()
