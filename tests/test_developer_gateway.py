import asyncio
import json
import threading
import time
from contextlib import closing
from contextlib import suppress

import httpx
import pytest
from fastapi.testclient import TestClient

import app as a
from developer_gateway import TaskRequest


@pytest.fixture
def engine(tmp_path, monkeypatch):
    monkeypatch.setattr(a, 'DB', tmp_path / 'chat.db')
    monkeypatch.setattr(a, 'PASSWORD', 'fixture-password-long-enough')
    monkeypatch.setattr(a, 'lock', asyncio.Lock())
    monkeypatch.setattr(a, 'ORIGIN', '')
    state = {'release': threading.Event(), 'requests': [], 'observed': None, 'failure': False}
    real = httpx.AsyncClient

    class Stream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'{"message":{"content":"proposed code"}}\n'
            while not state['release'].is_set():
                await asyncio.sleep(0.01)
            if not state['failure']:
                yield b'{"done":true,"done_reason":"stop","eval_count":2,"prompt_eval_count":17,"eval_duration":1000000000,"load_duration":1000}\n'

    async def handler(request):
        state['requests'].append(request)
        if request.url.path == '/api/tags':
            return httpx.Response(200, json={'models': [{'name': 'qwen4:latest'}]})
        if request.url.path == '/api/show':
            return httpx.Response(200, json={'model_info': {'general.architecture': 'qwen4', 'qwen4.context_length': state.get('model_limit',262144)}, 'parameters': 'num_ctx 65536'})
        if request.url.path == '/api/ps':
            return httpx.Response(200, json={'models': [{'name': 'qwen4:latest', 'context_length': state['observed'] or state['context']}]})
        body = json.loads(request.content)
        state['context'] = body['options']['num_ctx']
        return httpx.Response(200, stream=Stream())

    monkeypatch.setattr(a.httpx, 'AsyncClient', lambda *args, **kwargs: real(transport=httpx.MockTransport(handler)))
    with TestClient(a.app) as client:
        client.auth = (a.USERNAME, a.PASSWORD)
        yield client, state


def body(key='coding-task-1', context=65536):
    return {'request_id': key, 'content': 'Implement a real feature from repository context.', 'context': context}


def wait_for(client, task_id, states):
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        result = client.get('/api/dev/tasks/' + task_id).json()
        if result['state'] in states:
            return result
        time.sleep(0.01)
    raise AssertionError(result)


def test_authentication_and_origin_protect_all_development_operations(engine):
    client, state = engine
    assert client.get('/api/dev/capabilities', auth=None).status_code == 401
    assert client.post('/api/dev/tasks', json=body(), auth=None).status_code == 401
    assert client.post('/api/dev/tasks', json=body(), headers={'Origin': 'https://other.example'}).status_code == 403
    assert client.get('/api/dev/capabilities').json()['maximum_context'] == 125000


@pytest.mark.parametrize('context', [65536, 125000])
def test_large_context_job_returns_before_generation_and_reports_allocated_window(engine, context):
    client, state = engine
    response = client.post('/api/dev/tasks', json=body(context=context))
    assert response.status_code == 202
    task_id = response.json()['task_id']
    wait_for(client, task_id, {'running'})
    assert client.get('/api/status').status_code == 200
    assert not state['release'].is_set()
    state['release'].set()
    result = wait_for(client, task_id, {'completed', 'failed'})
    assert result['state'] == 'completed', result
    assert result['response'] == 'proposed code'
    assert result['metrics']['observed_context'] == context
    assert result['metrics']['context_verified'] is True
    assert result['metrics']['prompt_tokens'] == 17
    request = next(r for r in state['requests'] if r.url.path == '/api/chat')
    payload = json.loads(request.content)
    assert payload['options'] == {'num_ctx': context, 'num_predict': context//2}
    assert payload['think'] is False


def test_idempotency_does_not_run_same_task_twice_and_rejects_changed_settings(engine):
    client, state = engine
    first = client.post('/api/dev/tasks', json=body()).json()
    same = client.post('/api/dev/tasks', json=body()).json()
    assert same['task_id'] == first['task_id']
    assert client.post('/api/dev/tasks', json={**body(), 'content': 'Different task'}).status_code == 409
    state['release'].set()
    wait_for(client, first['task_id'], {'completed'})
    assert sum(r.url.path == '/api/chat' for r in state['requests']) == 1


def test_cancel_running_job_releases_lock_for_next_real_task(engine):
    client, state = engine
    first = client.post('/api/dev/tasks', json=body()).json()['task_id']
    wait_for(client, first, {'running'})
    assert client.post('/api/dev/tasks/' + first + '/cancel').json()['state'] == 'cancelled'
    second = client.post('/api/dev/tasks', json=body('next-task')).json()['task_id']
    state['release'].set()
    assert wait_for(client, second, {'completed', 'failed'})['state'] == 'completed'
    assert client.get('/api/dev/tasks/' + first).json()['state'] == 'cancelled'


def test_model_context_mismatch_and_incomplete_stream_cannot_claim_verified_completion(engine):
    client, state = engine
    state['observed'] = 4096
    first = client.post('/api/dev/tasks', json=body()).json()['task_id']
    state['release'].set()
    result = wait_for(client, first, {'completed', 'failed'})
    assert result['state'] == 'failed'
    assert result['metrics']['context_verified'] is False
    state['failure'] = True
    second = client.post('/api/dev/tasks', json=body('incomplete')).json()['task_id']
    assert wait_for(client, second, {'failed', 'completed'})['state'] == 'failed'


def test_restart_marks_running_jobs_interrupted_and_preserves_job_result(engine):
    client, state = engine
    task_id = client.post('/api/dev/tasks', json=body()).json()['task_id']
    wait_for(client, task_id, {'running'})
    # Exercise restart recovery without replaying an uncertain generation.
    a.app.state.developer_tasks.initialize()
    assert client.get('/api/dev/tasks/' + task_id).json()['state'] == 'interrupted'
    client.post('/api/dev/tasks/' + task_id + '/cancel')


def test_invalid_context_is_rejected_without_allocating_model_memory(engine):
    client, state = engine
    for context in [125001, 65536.5, True]:
        assert client.post('/api/dev/tasks', json=body(context=context)).status_code == 422
    assert not any(r.url.path == '/api/chat' for r in state['requests'])
    assert client.post('/api/dev/model-info', json={'model': 'missing'}).status_code == 400
    with pytest.raises(ValueError):
        TaskRequest(request_id='x', content=' ', context=65536)


def test_waiting_job_survives_shutdown_and_runs_after_restart(engine):
    client, state = engine
    tasks = a.app.state.developer_tasks

    async def hold_lock():
        await a.lock.acquire()

    client.portal.call(hold_lock)
    task_id = client.post('/api/dev/tasks', json=body()).json()['task_id']

    async def restart_worker():
        for _ in range(100):
            if tasks.active_id == task_id:
                break
            await asyncio.sleep(0.01)
        assert tasks.active_id == task_id
        tasks.stopping = True
        tasks.worker.cancel()
        with suppress(asyncio.CancelledError):
            await tasks.worker
        assert tasks.get(task_id)['state'] == 'queued'
        tasks.initialize()
        assert tasks.get(task_id)['state'] == 'queued'
        tasks.stopping = False
        tasks.worker = asyncio.create_task(tasks.loop())
        a.lock.release()

    client.portal.call(restart_worker)
    state['release'].set()
    assert wait_for(client, task_id, {'completed', 'failed'})['state'] == 'completed'
    assert sum(r.url.path == '/api/chat' for r in state['requests']) == 1


def test_completed_job_preserves_generation_revision_across_upgrades(engine, monkeypatch):
    client, state = engine
    monkeypatch.setattr(a, 'REVISION', 'submitted-revision')
    # Hold the shared lock so the worker starts only after the simulated upgrade.
    client.portal.call(a.lock.acquire)
    task_id = client.post('/api/dev/tasks', json=body()).json()['task_id']
    monkeypatch.setattr(a, 'REVISION', 'generation-revision')
    client.portal.call(a.lock.release)
    state['release'].set()
    result = wait_for(client, task_id, {'completed', 'failed'})
    assert result['state'] == 'completed'
    assert result['submitted_revision'] == 'submitted-revision'
    assert result['application_revision'] == 'generation-revision'
    monkeypatch.setattr(a, 'REVISION', 'next-service-revision')
    a.app.state.developer_tasks.initialize()
    assert client.get('/api/dev/tasks/' + task_id).json()['application_revision'] == 'generation-revision'


def test_developer_task_automatic_output_uses_context_not_fixed_cap():
    req=TaskRequest(request_id='auto',content='Write a complete module',context=65536)
    assert req.output_tokens==32768
    assert TaskRequest(request_id='manual',content='Task',context=65536,output_tokens=60000).output_tokens==60000


def test_omitted_context_clamps_to_verified_capacity_and_retry_reuses_resolved_job(engine,monkeypatch):
    client,state=engine
    monkeypatch.delenv('CREW_AUTO_CONTEXT_MAX',raising=False)
    state['model_limit']=65536
    request={'request_id':'runtime-default','content':'Implement a real feature'}
    first=client.post('/api/dev/tasks',json=request)
    assert first.status_code==202,first.text
    assert first.json()['requested_context']==65536
    assert first.json()['output_tokens']==32768
    retry=client.post('/api/dev/tasks',json=request)
    assert retry.json()['task_id']==first.json()['task_id']
    assert client.post('/api/dev/tasks',json={**request,'request_id':'bad-explicit','context':125000}).status_code==422
    assert client.post('/api/dev/tasks',json={**request,'request_id':'bad-output','output_tokens':70000}).status_code==422
    state['release'].set()
    result=wait_for(client,first.json()['task_id'],{'completed','failed'})
    assert result['state']=='completed' and result['metrics']['observed_context']==65536
    assert sum(r.url.path=='/api/chat' for r in state['requests'])==1


def test_operator_cap_controls_developer_default(engine,monkeypatch):
    client,_=engine
    monkeypatch.setenv('CREW_AUTO_CONTEXT_MAX','32768')
    cap=client.get('/api/dev/capabilities').json()
    assert cap['default_context']==32768 and cap['default_output_tokens']==16384
    req=TaskRequest(request_id='capped',content='Implement a feature')
    assert req.context==32768 and req.output_tokens==16384
