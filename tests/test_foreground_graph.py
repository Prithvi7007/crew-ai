"""Foreground chats use the same LangGraph nodes as durable background runs."""
import asyncio
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import app as a
import python_tools
from test_research_api import research_client  # shared mocked provider fixture


def events(response):
    assert response.status_code == 200, response.text
    return [json.loads(line) for line in response.text.splitlines()]


def test_graph_foreground_tools_and_saved_history(research_client, monkeypatch):
    client, calls = research_client
    monkeypatch.setattr(a, 'lock', asyncio.Lock())

    async def ready(): return True
    async def run(code, files):
        assert code == 'print(6 * 7)'
        assert files[0]['data'] == b'amount\n42'
        return {'code':code, 'stdout':'42', 'stderr':'', 'exit_code':0,
                'timed_out':False, 'truncated':False,
                'artifacts':[{'name':'result.txt','size':2,'data':'NDI='}]}

    monkeypatch.setattr(python_tools, 'ready', ready)
    monkeypatch.setattr(python_tools, 'run', run)
    fid = client.post('/api/files?name=data.csv', content=b'amount\n42').json()['id']
    out = events(client.post('/api/chat', json={'model':'test','content':'calculate the total',
                   'tool_mode':'auto','file_ids':[fid]}))
    assert out[0]['type'] == 'queued'
    assert any(x['type']=='workflow' for x in out)
    assert any(x['type']=='tool_start' for x in out)
    assert out[-1]['type']=='done', out
    assert out[-1]['metrics']['workflow']=='langgraph-v1'
    cid=out[-1]['conversation_id']
    saved=client.get('/api/conversations/'+cid).json()['messages']
    assert len(saved)==2
    assert saved[-1]['evidence']['python'][0]['artifacts'][0]['data']=='NDI='
    assert saved[-1]['evidence']['plan']['routing']['auto_python']
    assert any(m['role']=='tool' and 'NDI=' not in m['content'] for body in calls for m in body['messages'])
    assert client.get('/api/runs').json()==[]
    assert not a.lock.locked()


def test_graph_foreground_cancellation_stops_python(research_client,monkeypatch):
    client,_=research_client
    monkeypatch.setattr(a, 'lock', asyncio.Lock())
    started, cleaned = threading.Event(), threading.Event()
    async def ready():return True
    async def run(*args):
        started.set()
        try:await asyncio.Event().wait()
        finally:cleaned.set()
    monkeypatch.setattr(python_tools,'ready',ready)
    monkeypatch.setattr(python_tools,'run',run)
    with ThreadPoolExecutor() as pool:
        future=pool.submit(client.post,'/api/chat',json={'model':'test','content':'calculate the total',
                           'execution_engine':'graph','tool_mode':'auto'})
        assert started.wait(5)
        identifier=next(iter(a.chat_requests))
        assert client.post('/api/chat/'+identifier+'/cancel').status_code==200
        assert events(future.result(timeout=10))[-1]['type']=='cancelled'
    assert cleaned.wait(2)
    assert not a.lock.locked()
    assert client.get('/api/conversations').json()==[]
    assert client.get('/api/runs').json()==[]


def test_graph_foreground_chat_only_never_exposes_tools(research_client,monkeypatch):
    client,calls=research_client
    monkeypatch.setattr(a, 'lock', asyncio.Lock())
    async def forbidden(*args):raise AssertionError('Disabled tool was called')
    monkeypatch.setattr(python_tools,'run',forbidden)
    out=events(client.post('/api/chat',json={'model':'test','content':'create a PDF',
                   'execution_engine':'graph','tool_mode':'off','python':True,'web_search':True}))
    assert out[-1]['type']=='done', out
    assert not any(body.get('tools') for body in calls)
    assert not any(x['type']=='tool_start' for x in out)
    with closing(a.db()) as c:
        assert c.execute('SELECT count(*) FROM tool_operations').fetchone()[0]==0


def test_default_manual_chat_and_explicit_legacy_compatibility(research_client,monkeypatch):
    client,calls=research_client
    monkeypatch.setattr(a,'lock',asyncio.Lock())
    payload={'model':'test','content':'Hello'}
    default=events(client.post('/api/chat',json=payload))
    assert default[-1]['type']=='done',default
    assert default[-1]['metrics']['workflow']=='langgraph-v1'
    assert len(calls)==1 and 'tools' not in calls[0]
    legacy=events(client.post('/api/chat',json={**payload,'execution_engine':'legacy'}))
    assert legacy[-1]['type']=='done',legacy
    assert 'workflow' not in legacy[-1]['metrics']
    assert len(calls)==2
    # An omitted engine still serializes identically to v0.8 durable requests.
    assert a.Chat(**payload).model_dump_json()==a.Chat(**payload,execution_engine='legacy').model_dump_json()
