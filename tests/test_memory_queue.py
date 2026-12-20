"""Deferred graph capture is atomic, replay-safe and interruptible."""
import asyncio
import json
from contextlib import closing
from types import SimpleNamespace
import app as a
import memory_queue as q
import memory_store
import memory_context
import model_backend
from test_research_api import research_client

def setup(client,monkeypatch):
    monkeypatch.setattr(a,'lock',asyncio.Lock())
    monkeypatch.setattr(q,'IDLE_GRACE',3600)
    assert client.patch('/api/projects/personal',json={'settings':{'memory_mode':'auto'}}).status_code==200

def turn(client,text='I prefer concise answers.'):
    r=client.post('/api/chat',json={'model':'test','content':text,'execution_engine':'graph'})
    out=[json.loads(line) for line in r.text.splitlines()]
    assert out[-1]['type']=='done',out
    return out[-1]['conversation_id'],next(e['memory'] for e in out if e['type']=='memory')

def report(client,cid):
    return client.get('/api/conversations/'+cid).json()['messages'][-1]['evidence']['memory']

def test_capture_is_deferred_and_grounded(research_client,monkeypatch):
    client,_=research_client;setup(client,monkeypatch)
    extracts=[]
    async def complete(ollama,req,messages,schema,output_tokens):
        extracts.append(req.content)
        return {'memories':[{'key':'style','quote':req.content,'kind':'preference'}]}, {'eval_count':4}
    monkeypatch.setattr(model_backend,'complete_json',complete)
    cid,first=turn(client)
    assert first['capture_status']=='queued' and not extracts
    endpoint=f"/api/conversation-memory/{cid}/captures/{first['capture_ref']['message_id']}"
    assert client.get(endpoint).json()['capture_status']=='queued'
    other=client.post('/api/projects',json={'name':'Other'}).json()['id']
    assert client.get(endpoint,params={'project_id':other}).status_code==404
    assert client.get('/api/memory').json()['items']==[]
    assert client.portal.call(q.run_one,vars(a))
    assert extracts==['I prefer concise answers.']
    assert report(client,cid)['capture_status']=='completed'
    assert client.get(endpoint).json()['capture_status']=='completed'
    assert client.get('/api/memory').json()['items'][0]['text']=='I prefer concise answers.'
    assert not client.portal.call(q.run_one,vars(a))

def test_clear_empty_memory_invalidates_queued_capture(research_client,monkeypatch):
    client,_=research_client;setup(client,monkeypatch)
    cid,_=turn(client)
    with closing(a.db()) as db:before=memory_store.epoch(db,'personal')
    assert client.delete('/api/memory').status_code==204
    with closing(a.db()) as db:assert memory_store.epoch(db,'personal')>before
    assert client.portal.call(q.run_one,vars(a))
    assert report(client,cid)['capture_status']=='skipped'
    assert client.get('/api/memory').json()['items']==[]

def test_source_deletion_cascades_and_restart_requeues(research_client,monkeypatch):
    client,_=research_client;setup(client,monkeypatch)
    cid,_=turn(client)
    with closing(a.db()) as db,db:
        db.execute("UPDATE memory_capture_jobs SET state='running'")
        q.recover(db)
        assert db.execute('SELECT state FROM memory_capture_jobs').fetchone()[0]=='queued'
    assert client.delete('/api/conversations/'+cid).status_code==204
    with closing(a.db()) as db:assert db.execute('SELECT count(*) FROM memory_capture_jobs').fetchone()[0]==0

def test_pending_interactive_chat_preempts_capture(research_client,monkeypatch):
    client,_=research_client;setup(client,monkeypatch)
    cid,_=turn(client)
    started=asyncio.Event();cancelled=[]
    async def slow(*args):
        started.set()
        try:await asyncio.Event().wait()
        finally:cancelled.append(True)
    monkeypatch.setattr(memory_context,'candidates',slow)
    async def scenario():
        task=asyncio.create_task(q.run_one(vars(a)))
        await asyncio.wait_for(started.wait(),2)
        a.chat_requests['fixture-priority']={'owns_slot':False}
        try:assert await asyncio.wait_for(task,2) is False
        finally:a.chat_requests.pop('fixture-priority',None)
        assert not a.lock.locked()
    client.portal.call(scenario)
    assert cancelled==[True]
    assert report(client,cid)['capture_status']=='queued'
    with closing(a.db()) as db:assert db.execute('SELECT state FROM memory_capture_jobs').fetchone()[0]=='queued'

def test_explicit_remember_is_not_deferred():
    assert not q.defer(SimpleNamespace(content='Please remember I prefer brief answers.'),'auto')
    assert not q.defer(SimpleNamespace(content='I prefer brief answers.'),'explicit')
    assert q.defer(SimpleNamespace(content='I prefer brief answers.'),'auto')


def test_timeout_still_commits_locally_resolved_correction(research_client,monkeypatch):
    client,_=research_client;setup(client,monkeypatch)
    async def complete(_ollama,req,*args):
        return {'memories':[{'key':'inventory','quote':req.content,'kind':'fact'}]},{}
    monkeypatch.setattr(model_backend,'complete_json',complete)
    cid,_=turn(client,'Inventory is 100 units.')
    assert client.portal.call(q.run_one,vars(a))
    base=client.get('/api/memory').json()['items'][0]
    assert base['text']=='Inventory is 100 units.'
    response=client.post('/api/chat',json={'model':'test','content':'Increase inventory by 20%.',
                         'conversation_id':cid,'execution_engine':'graph'})
    out=[json.loads(line) for line in response.text.splitlines()]
    assert out[-1]['type']=='done'
    async def stalled(*args):
        await asyncio.Event().wait()
    monkeypatch.setattr(model_backend,'complete_json',stalled)
    monkeypatch.setattr(q,'CAPTURE_TIMEOUT',.05)
    monkeypatch.setattr(q,'POLL',.01)
    assert client.portal.call(q.run_one,vars(a))
    updated=client.get('/api/memory').json()['items'][0]
    assert updated['id']==base['id'] and updated['text']=='Inventory is 120 units.'
    final=report(client,cid)
    assert final['capture_status']=='completed' and final['saved'][0]['text']==updated['text']
    assert any('timed out' in warning for warning in final['warnings'])
