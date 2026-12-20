import json
from contextlib import closing

import httpx
import pytest
from fastapi.testclient import TestClient

import app as a
import research_chat
import research_store


@pytest.fixture
def research_client(tmp_path, monkeypatch):
    monkeypatch.setattr(a, 'DB', tmp_path / 'chat.db')
    monkeypatch.setattr(a, 'PASSWORD', 'test-password-long-enough')
    monkeypatch.setattr(a, 'ORIGIN', '')
    real = httpx.AsyncClient
    calls = []
    def handler(request):
        if request.url.path == '/api/tags':
            return httpx.Response(200, json={'models': [{'name': 'test'}]})
        payload = json.loads(request.content); calls.append(payload)
        if payload.get('tools') and not any(m['role'] == 'tool' for m in payload['messages']):
            event = {'message': {'tool_calls': [{'function': {'name': 'run_python', 'arguments': {'code': 'print(6 * 7)'}}}]}, 'done': True}
        else:
            event = {'message': {'content': 'The answer is 42 [F1].'}, 'done': True, 'eval_count': 7}
        return httpx.Response(200, text=json.dumps(event) + '\n')
    monkeypatch.setattr(a.httpx, 'AsyncClient', lambda *args, **kwargs: real(transport=httpx.MockTransport(handler)))
    with TestClient(a.app) as client:
        client.auth = (a.USERNAME, a.PASSWORD)
        yield client, calls


def events(response):
    return [json.loads(x) for x in response.text.splitlines()]


def test_file_grounding_history_bytes_delete_and_evidence_cascade(research_client):
    c, calls = research_client
    data = b'revenue is 42\nsecond line'
    uploaded = c.post('/api/files?name=report.txt', content=data)
    assert uploaded.status_code == 200
    fid = uploaded.json()['id']
    assert c.get('/api/files').json()[0]['id'] == fid
    downloaded = c.get('/api/files/' + fid)
    assert downloaded.content == data and downloaded.headers['content-type'] == 'application/octet-stream'
    out = events(c.post('/api/chat', json={'model': 'test', 'content': 'What is revenue?', 'file_ids': [fid]}))
    assert out[-1]['type'] == 'done'
    source = next(e for e in out if e['type'] == 'sources')['evidence']['sources'][0]
    assert source['locator'] == 'lines 1-2' and source['text'] == data.decode()
    assert calls[0]['messages'][0]['role'] == 'system' and 'revenue is 42' in calls[0]['messages'][0]['content']
    cid = out[-1]['conversation_id']
    saved = c.get('/api/conversations/' + cid).json()['messages'][-1]
    assert saved['evidence']['sources'] == [source]
    assert c.delete('/api/files/' + fid).status_code == 204
    assert c.get('/api/files/' + fid).status_code == 404
    assert c.get('/api/conversations/' + cid).json()['messages'][-1]['evidence']['sources'] == [source]
    assert c.delete('/api/conversations/' + cid).status_code == 204
    with closing(a.db()) as conn:
        assert conn.execute('SELECT count(*) FROM research_evidence').fetchone()[0] == 0


def test_auth_origin_invalid_and_missing_files(research_client):
    c, calls = research_client
    assert c.get('/api/files', auth=('x', 'y')).status_code == 401
    assert c.post('/api/files?name=a.txt', content=b'ok', headers={'Origin': 'https://evil.invalid'}).status_code == 403
    assert c.post('/api/files?name=../a.txt', content=b'ok').status_code == 422
    out = c.post('/api/chat', json={'model': 'test', 'content': 'hello', 'file_ids': ['missing']})
    assert out.status_code == 404 and calls == [] and not a.lock.locked()


def test_tool_flags_off_never_send_files_or_run_search_python(research_client, monkeypatch):
    c, calls = research_client
    async def forbidden(*args):
        raise AssertionError('Disabled tool ran')
    monkeypatch.setattr(research_chat, 'search', forbidden)
    monkeypatch.setattr(research_chat.python_tools, 'run', forbidden)
    c.post('/api/files?name=secret.txt', content=b'private text')
    out = events(c.post('/api/chat', json={'model': 'test', 'content': 'hi'}))
    assert out[-1]['type'] == 'done'
    assert calls[0]['messages'] == [{'role': 'user', 'content': 'hi'}]
    assert 'tools' not in calls[0]


def test_search_results_and_failure_are_visible_and_persisted(research_client, monkeypatch):
    c, calls = research_client
    async def fake(endpoint, query):
        assert query == 'news'
        return [{'name': 'Official', 'text': 'A measured result', 'locator': 'search excerpt',
                 'url': 'https://example.org', 'kind': 'web', 'retrieved': '2026-12-11'}]
    monkeypatch.setattr(research_chat, 'search', fake)
    out = events(c.post('/api/chat', json={'model': 'test', 'content': 'news', 'web_search': True, 'execution_engine':'legacy'}))
    source = out[2]['evidence']['sources'][0]
    assert source['label'] == 'W1'
    assert 'A measured result' in calls[0]['messages'][0]['content']
    async def fail(*args):
        from web_research import SearchUnavailable
        raise SearchUnavailable('Search offline')
    monkeypatch.setattr(research_chat, 'search', fail)
    out = events(c.post('/api/chat', json={'model': 'test', 'content': 'news', 'web_search': True, 'execution_engine':'legacy'}))
    assert out[2]['evidence']['warnings'] == ['Search offline']
    assert out[2]['evidence']['sources'] == []


def test_python_tool_loop_exact_inputs_output_and_history(research_client, monkeypatch):
    c, calls = research_client
    # A memory-enabled project without a configured embedder reports semantic
    # unavailability. Explicit mode avoids an unrelated capture model call.
    monkeypatch.delenv('CREW_MEMORY_EMBED_MODEL', raising=False)
    c.patch('/api/projects/personal', json={'settings': {'memory_mode': 'explicit'}})
    async def ready(): return True
    async def run(code, files):
        assert code == 'print(6 * 7)'
        assert files[0]['data'] == b'amount\n42'
        return {'code': code, 'stdout': '42\n', 'stderr': '', 'exit_code': 0, 'timed_out': False,
                'truncated': False, 'artifacts': [{'name': 'result.txt', 'data': 'NDI=', 'size': 2}]}
    monkeypatch.setattr(research_chat.python_tools, 'ready', ready)
    monkeypatch.setattr(research_chat.python_tools, 'run', run)
    fid = c.post('/api/files?name=data.csv', content=b'amount\n42').json()['id']
    out = events(c.post('/api/chat', json={'model': 'test', 'content': 'calculate', 'file_ids': [fid], 'python': True, 'execution_engine':'legacy'}))
    assert [x['type'] for x in out] == ['queued', 'starting', 'sources', 'tool_start', 'tool_result', 'delta', 'memory', 'done']
    assert out[6]['memory']['retrieval']['method'] == 'unavailable'
    assert out[6]['memory']['used'] == []
    assert out[4]['result']['stdout'] == '42\n'
    assert len(calls) == 2
    tool = calls[1]['messages'][-1]
    assert tool['role'] == 'tool' and 'NDI=' not in tool['content'] and 'result.txt' in tool['content']
    saved = c.get('/api/conversations/' + out[-1]['conversation_id']).json()['messages'][-1]
    assert saved['evidence']['python'][0]['artifacts'][0]['data'] == 'NDI='


def test_unavailable_python_is_explicit(research_client, monkeypatch):
    c, calls = research_client
    async def ready(): return False
    monkeypatch.setattr(research_chat.python_tools, 'ready', ready)
    out = events(c.post('/api/chat', json={'model': 'test', 'content': 'calculate', 'python': True}))
    assert out[-1]['type'] == 'error' and 'unavailable' in out[-1]['message']
    assert calls == [] and not a.lock.locked()


def test_upload_size_guard_is_streamed(research_client, monkeypatch):
    c, _ = research_client
    monkeypatch.setattr(research_store, 'MAX_UPLOAD', 2)
    assert c.post('/api/files?name=x.txt', content=b'123').status_code == 413


def test_cancel_during_python_releases_slot_and_does_not_persist(research_client, monkeypatch):
    import asyncio
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from test_activity import wait_for
    c, _ = research_client
    started, cleaned = threading.Event(), threading.Event()
    async def ready(): return True
    async def slow(*args):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cleaned.set()
    monkeypatch.setattr(research_chat.python_tools, 'ready', ready)
    monkeypatch.setattr(research_chat.python_tools, 'run', slow)
    with ThreadPoolExecutor() as pool:
        request = pool.submit(c.post, '/api/chat', json={'model': 'test', 'content': 'calculate', 'python': True})
        assert started.wait(3)
        request_id = next(iter(a.chat_requests))
        assert c.post('/api/chat/' + request_id + '/cancel').status_code == 200
        assert events(request.result(timeout=3))[-1]['type'] == 'cancelled'
    assert cleaned.wait(1) and not a.lock.locked()
    assert c.get('/api/conversations').json() == []


def test_python_budget_prevents_unbounded_tool_loop(research_client, monkeypatch):
    c, _ = research_client
    monkeypatch.setattr(research_chat, 'MAX_CALLS', 0)
    async def ready(): return True
    monkeypatch.setattr(research_chat.python_tools, 'ready', ready)
    out = events(c.post('/api/chat', json={'model': 'test', 'content': 'calculate', 'python': True, 'execution_engine':'legacy'}))
    assert out[-1]['type'] == 'error' and 'budget' in out[-1]['message']
    assert not any(x['type'] == 'tool_start' for x in out)
    assert not a.lock.locked()


def test_outer_stream_close_awaits_inner_generation_cleanup(research_client, monkeypatch):
    c, _ = research_client
    cleaned = []
    async def generate(*args):
        try:
            yield {'type': 'delta', 'content': 'partial'}
        finally:
            import asyncio
            await asyncio.sleep(0)
            cleaned.append(True)
    monkeypatch.setattr(research_chat, 'generate', generate)
    async def scenario():
        response = await a.chat(a.Chat(model='test', content='slow reader', execution_engine='legacy'))
        stream = response.body_iterator
        assert json.loads(await anext(stream))['type'] == 'queued'
        assert json.loads(await anext(stream))['type'] == 'starting'
        assert json.loads(await anext(stream))['type'] == 'delta'
        assert a.lock.locked()
        await stream.aclose()
        assert cleaned and not a.lock.locked()
    c.portal.call(scenario)


def test_retrieval_reads_no_blobs_and_bounds_aggregate_before_parse(research_client, monkeypatch):
    c, _ = research_client
    fid = c.post('/api/files?name=a.txt', content=b'hello').json()['id']
    with closing(a.db()) as conn:
        sql = []
        conn.set_trace_callback(sql.append)
        _, inputs = research_store.selected(conn, [fid])
        assert 'data' not in inputs[0] and not any('SELECT data' in x for x in sql)
        sql.clear()
        monkeypatch.setattr(research_store, 'MAX_RETRIEVAL', 1)
        with pytest.raises(ValueError, match='memory policy'):
            research_store.selected(conn, [fid])
        assert not any('SELECT chunks' in x for x in sql)


def test_final_json_context_budget_preserves_relevant_window(research_client):
    c, _ = research_client
    phrase = 'Revenue forecast: 42 million.'
    text = ('Introduction "quoted" \\ escaped. ' * 600) + phrase
    with closing(a.db()) as conn, conn:
        fid = research_store.put(conn, 'report.pdf', b'fixture', [{'locator': 'page 1', 'text': text}])['id']
    async def prepare():
        with closing(a.db()) as conn:
            return await research_chat.prepare(a.Chat(model='test', content='What is the revenue forecast?', context=2048, file_ids=[fid]), conn, [])
    evidence, _, messages = c.portal.call(prepare)
    assert phrase in evidence['sources'][0]['text']
    assert phrase in messages[0]['content']
    assert sum(len(m['content'].encode()) for m in messages) <= 2048 * 3


def test_escaped_web_excerpt_trims_without_file_identity(research_client, monkeypatch):
    c, calls = research_client
    phrase = 'Revenue forecast: 42 million.'
    async def search(*args):
        return [{'kind': 'web', 'name': 'Report', 'locator': 'search excerpt', 'url': 'https://example.org',
                 'text': ('"\\' * 1400) + phrase, 'retrieved': '2026-12-11'}]
    monkeypatch.setattr(research_chat, 'search', search)
    out = events(c.post('/api/chat', json={'model': 'test', 'content': 'What is the revenue forecast?', 'context': 2048, 'web_search': True, 'execution_engine':'legacy'}))
    assert out[-1]['type'] == 'done'
    assert phrase in next(x for x in out if x['type'] == 'sources')['evidence']['sources'][0]['text']
    assert phrase in calls[0]['messages'][0]['content']
    assert sum(len(m['content'].encode()) for m in calls[0]['messages']) <= 2048 * 3
