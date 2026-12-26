"""Project isolation, immutable plans and real queue lifecycle with simulated providers."""
import asyncio
import copy
import json
import time
from contextlib import closing
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

import app as a
import plugin_registry as plugins
import research_chat
from context_window import choose_history

MANIFEST={'id':'forecast-summary','name':'Forecast summary','version':'1.0.0',
 'description':'Summarize a selected CSV. Read /work/input/plugin-arguments.json for arguments.',
 'parameters':{'type':'object','properties':{'column':{'type':'string'}},'required':['column'],'additionalProperties':False},
 'code':"import json\nprint(json.load(open('/work/input/plugin-arguments.json'))['column'])"}


@pytest.fixture
def client(tmp_path,monkeypatch):
    monkeypatch.setattr(a,'DB',tmp_path/'chat.db');monkeypatch.setattr(a,'PASSWORD','test-password-long-enough')
    monkeypatch.setattr(a,'ORIGIN','')
    a.lock=asyncio.Lock()
    calls=[];real=httpx.AsyncClient
    def handler(req):
        if req.url.path=='/api/tags':return httpx.Response(200,json={'models':[{'name':'fixture'}]})
        if req.url.path=='/api/show':return httpx.Response(200,json={'model_info':{'general.architecture':'test','test.context_length':65536}})
        calls.append(json.loads(req.content))
        return httpx.Response(200,text=json.dumps({'message':{'content':'Synthetic forecast = 42'},'done':True,'eval_count':5})+'\n')
    monkeypatch.setattr(a.httpx,'AsyncClient',lambda *args,**kwargs:real(transport=httpx.MockTransport(handler)))
    with TestClient(a.app) as c:
        c.auth=(a.USERNAME,a.PASSWORD);yield c,calls
    assert not a.lock.locked() and not a.chat_requests


def project(c,name='Forecasting'):
    r=c.post('/api/projects',json={'name':name});assert r.status_code==200,r.text
    return r.json()['id']


def chat(pid,**kw):return {'project_id':pid,'model':'fixture','content':'Forecast synthetic attendance',**kw}


def submit(c,pid,**kw):
    r=c.post('/api/runs',json={'request_key':str(uuid4()),'chat':chat(pid,**kw)})
    assert r.status_code==200,r.text
    return r.json()


def wait(c,run,pid,state='completed'):
    for _ in range(100):
        r=c.get('/api/runs/'+run['id'],params={'project_id':pid}).json()
        if r['state']==state:return r
        if r['state'] in {'failed','interrupted'} and state!='failed':pytest.fail(str(r))
        time.sleep(.02)
    pytest.fail(str(r))


def test_personal_migration_project_membership_and_cascade(client):
    c,calls=client
    with closing(a.db()) as db,db:
        db.execute('INSERT INTO conversations VALUES (?,?,?,?)',('legacy','Old chat','fixture',0))
        db.execute('INSERT INTO messages(conversation_id,role,content) VALUES (?,?,?)',('legacy','user','old'))
    p=project(c);other=project(c,'Other')
    assert c.get('/api/conversations').json()[0]['id']=='legacy'
    assert c.get('/api/conversations',params={'project_id':p}).json()==[]
    assert c.get('/api/conversations/legacy',params={'project_id':p}).status_code==404
    f=c.post('/api/files',params={'name':'data.csv','project_id':p},content=b'week,revenue\n1,42').json()['id']
    assert c.get('/api/files').json()==[]
    for method in ('get','delete'):
        assert getattr(c,method)('/api/files/'+f,params={'project_id':other}).status_code==404
    assert c.post('/api/chat',json=chat(other,file_ids=[f])).status_code==404
    assert c.post('/api/chat',json=chat(other,conversation_id='legacy')).status_code==404
    assert c.patch('/api/projects/'+p,json={'settings':{'file_ids':[f]}}).status_code==200
    run=wait(c,submit(c,p,file_ids=[f]),p)
    assert c.get('/api/conversations/'+run['conversation_id']).status_code==404
    assert c.get('/api/conversations/'+run['conversation_id'],params={'project_id':p}).status_code==200
    assert c.delete('/api/projects/'+p).status_code==204
    assert c.get('/api/runs/'+run['id'],params={'project_id':p}).status_code==404
    assert c.get('/api/files/'+f,params={'project_id':p}).status_code==404
    assert c.delete('/api/projects/personal').status_code==409
    with closing(a.db()) as db:assert db.execute('PRAGMA foreign_key_check').fetchall()==[]



def test_delete_waits_for_terminal_worker_cleanup_without_cancelling(client):
    c,_=client
    pid=project(c)
    run=wait(c,submit(c,pid),pid)
    # Emulate the deterministic interval between durable terminal state and
    # removal of the request entry. No actual network/provider operation.
    key='analysis-'+run['id']
    async def install_cleanup():
        manager=a.app.state.analysis_runs
        existing=manager.tasks.get(run['id'])
        if existing is not None:
            await asyncio.shield(existing)
        began=asyncio.Event()
        async def cleanup():
            began.set()
            await asyncio.sleep(.05)
            a.chat_requests.pop(key,None)
        task=asyncio.create_task(cleanup())
        a.chat_requests[key]={'id':key,'kind':'analysis','project_id':pid,
                              'task':task,'owns_slot':False}
        await began.wait()
    c.portal.call(install_cleanup)
    assert c.delete('/api/projects/'+pid).status_code==204
    assert key not in a.chat_requests


def test_snapshot_idempotency_resume_and_comparison(client):
    c,calls=client;p=project(c)
    assert c.patch('/api/projects/'+p,json={'instructions':'Use weekly seasonality'}).status_code==200
    body={'request_key':'stable','chat':chat(p,context=65536,output_tokens=2048)}
    first=c.post('/api/runs',json=body).json()
    assert c.post('/api/runs',json=body).json()['id']==first['id']
    assert c.post('/api/runs',json={**body,'chat':chat(p,content='different')}).status_code==409
    saved=wait(c,first,p)
    assert saved['response']=='Synthetic forecast = 42'
    assert saved['plan']['instructions']=='Use weekly seasonality'
    assert calls[-1]['options']=={'num_ctx':65536,'num_predict':2048}
    assert calls[-1]['messages'][0]['content']=='Use weekly seasonality'
    assert saved['submitted_revision']==a.REVISION and saved['application_revision']==a.REVISION
    seqs=[e['seq'] for e in saved['events']];assert seqs==list(range(1,len(seqs)+1))
    tail=c.get('/api/runs/'+first['id'],params={'project_id':p,'after':seqs[-1]}).json();assert tail['events']==[]
    c.patch('/api/projects/'+p,json={'instructions':'Use daily seasonality'})
    second=wait(c,submit(c,p),p)
    comparison=c.get('/api/runs/compare',params={'left':first['id'],'right':second['id'],'project_id':p}).json()
    assert [r['plan']['instructions'] for r in comparison['runs']]==['Use weekly seasonality','Use daily seasonality']
    assert c.get('/api/runs/'+first['id']).status_code==404
    assert c.get('/api/runs/compare',params={'left':first['id'],'right':second['id']}).status_code==404
    retry=c.post('/api/runs',json={'request_key':'retry','parent_run_id':first['id'],'chat':chat(p)}).json()
    assert wait(c,retry,p)['parent_run_id']==first['id']


def test_block_delete_and_cancel_waits_for_inner_cleanup(client,monkeypatch):
    c,calls=client;p=project(c);cleaned=[];started=[]
    async def slow(*args,**kwargs):
        try:
            started.append(True);yield {'type':'delta','content':'partial'}
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(.01);cleaned.append(True)
    import model_backend
    monkeypatch.setattr(model_backend,'stream_turn',slow)
    f=c.post('/api/files',params={'name':'data.csv','project_id':p},content=b'week,revenue\n1,42').json()['id']
    first=submit(c,p,file_ids=[f]);wait(c,first,p,'running')
    for _ in range(100):
        if started:break
        time.sleep(.01)
    assert started
    second=submit(c,p,file_ids=[f])
    assert c.delete('/api/projects/'+p).status_code==409
    assert c.delete('/api/files/'+f,params={'project_id':p}).status_code==409
    assert c.post('/api/runs/'+second['id']+'/cancel',params={'project_id':p}).json()['state']=='cancelled'
    assert c.post('/api/runs/'+first['id']+'/cancel',params={'project_id':p}).json()['state']=='cancelled'
    assert cleaned and not a.lock.locked()
    cancelled=c.get('/api/runs/'+first['id'],params={'project_id':p}).json()
    assert cancelled['response']=='partial'
    assert c.delete('/api/files/'+f,params={'project_id':p}).status_code==204


def test_model_metadata_and_context_validation(client):
    c,_=client;p=project(c)
    assert c.post('/api/chat',json=chat(p,context=125000)).status_code==422
    assert c.post('/api/chat',json=chat(p,context=4096,output_tokens=4096)).status_code==422
    assert c.patch('/api/projects/'+p,json={'settings':{'output_tokens':4096}}).status_code==422
    assert c.patch('/api/projects/'+p,json={'settings':{'nonsense':True}}).status_code==422
    assert c.post('/api/runs',json={'request_key':'bad','chat':{'content':'x'}}).status_code==422


def test_plugin_immutability_permissions_and_frozen_execution(client,monkeypatch):
    c,calls=client;p=project(c)
    installed=c.post('/api/plugins',json=MANIFEST);assert installed.status_code==200,installed.text
    desc=installed.json();key=desc['key']
    assert key not in next(x for x in c.get('/api/projects').json() if x['id']==p)['settings']['plugins']
    assert c.post('/api/plugins',json={**MANIFEST,'code':'print(666)'}).status_code==409
    assert c.patch('/api/projects/'+p,json={'settings':{'plugins':[key]}}).status_code==200
    assert c.post('/api/chat',json=chat(p,web_search=True)).status_code==403
    async def ready():return True
    ran=[]
    async def run(code,inputs):
        ran.append((code,inputs))
        return {'code':code,'stdout':'revenue\n','stderr':'','exit_code':0,'timed_out':False,'artifacts':[]}
    monkeypatch.setattr(research_chat.python_tools,'ready',ready);monkeypatch.setattr(research_chat.python_tools,'run',run)
    async def actual():
        req=a.Chat(**chat(p,python=True));plan=await a.validate_chat(req);req._plan=plan
        alias=plugins.tool_name(plan['plugins'][0]);base=httpx._client.AsyncClient
        def handler(request):
            payload=json.loads(request.content);calls.append(payload)
            event={'done':True,'message':{'content':'Calculated revenue'}} if any(m['role']=='tool' for m in payload['messages']) else {'done':True,'message':{'tool_calls':[{'function':{'name':alias,'arguments':{'column':'revenue'}}}]}}
            return httpx.Response(200,text=json.dumps(event)+'\n')
        with closing(a.db()) as db,db:db.execute('UPDATE tool_plugins SET installed=0')
        monkeypatch.setattr(a.httpx,'AsyncClient',lambda *args,**kw:base(transport=httpx.MockTransport(handler)))
        evidence={'sources':[],'warnings':[],'python':[]}
        out=[i async for i in research_chat.generate(a.OLLAMA,req,[{'role':'user','content':'go'}],[],evidence)]
        assert out[-1]['type']=='model_done' and evidence['python'][0]['plugin']['digest']==desc['digest']
        assert calls[-2]['tools'][0]['function']['name']==alias
        assert all(t['function']['name']!='run_python' for t in calls[-2]['tools'])
    c.portal.call(actual)
    assert ran[0][0]==MANIFEST['code']
    assert json.loads(ran[0][1][-1]['data'])=={'column':'revenue'}


@pytest.mark.parametrize('patch',[{'runtime':'host'},{'schema_version':2},{'id':'python'},
 {'parameters':{'type':'object','properties':{'x':{'type':'object'}}}},
 {'parameters':{'type':'object','properties':{},'additionalProperties':True}},
 {'parameters':{'type':'object','properties':{'x':{'type':'number','enum':[float('inf')]}}}}])
def test_reject_unsupported_manifest(patch):
    with pytest.raises(ValueError):
        params={**MANIFEST,**patch}
        # Registry validation is shared by install and API.
        class Dummy:
            def execute(*args):raise AssertionError('Invalid manifest reached database')
        plugins.install(Dummy(),params)


@pytest.mark.parametrize('args',[{}, {'column':1},{'column':'revenue','extra':1}])
def test_plugin_arguments_strict(args):
    with pytest.raises(ValueError):plugins.validate_arguments(MANIFEST['parameters'],args)


def test_context_pairs_unicode_and_no_mutation():
    messages=[{'role':'user','content':'é'*5,'meta':'keep'},{'role':'assistant','content':'猫'*4},
              {'role':'user','content':'new'},{'role':'assistant','content':'reply'}, {'role':'user','content':'unfinished'}]
    before=copy.deepcopy(messages)
    kept,meta=choose_history(messages,'?',12,5,mode='recent')
    assert kept==messages[2:4] and meta['omitted_messages']==3 and meta['history_bytes']==8
    assert meta['input_bytes']<=meta['budget_bytes'] and messages==before
    kept[0]['content']='changed';assert messages==before
    with pytest.raises(ValueError):choose_history([], 'long'*100,10,1)
    with pytest.raises(ValueError):choose_history(messages,'?',12,5,mode='strict')
    with pytest.raises(ValueError):choose_history([], '',True,1)
    # A newer complete pair that does not fit blocks inclusion of an older smaller pair.
    h=[{'role':'user','content':'a'},{'role':'assistant','content':'b'},{'role':'user','content':'x'*100},{'role':'assistant','content':'y'}]
    assert choose_history(h,'',10,1,mode='recent')[0]==[]


def test_queue_uses_frozen_instructions_and_file_delete_guard(client):
    c,calls=client;p=project(c)
    c.portal.call(a.lock.acquire)
    try:
        c.patch('/api/projects/'+p,json={'instructions':'frozen A'})
        one=submit(c,p)
        wait(c,one,p,'running')
        two=submit(c,p)
        c.patch('/api/projects/'+p,json={'instructions':'future B'})
    finally:c.portal.call(a.lock.release)
    wait(c,one,p);wait(c,two,p)
    assert all(call['messages'][0]['content']=='frozen A' for call in calls)


def test_uninstall_removes_future_grants_and_no_consent_sends_no_tools(client,monkeypatch):
    c,calls=client;p=project(c)
    key=c.post('/api/plugins',json=MANIFEST).json()['key']
    c.patch('/api/projects/'+p,json={'settings':{'plugins':[key]}})
    out=c.post('/api/chat',json=chat(p)).text
    assert json.loads(out.splitlines()[-1])['type']=='done' and 'tools' not in calls[-1]
    assert c.delete('/api/plugins/'+MANIFEST['id']+'/'+MANIFEST['version']).status_code==200
    settings=next(x for x in c.get('/api/projects').json() if x['id']==p)['settings']
    assert key not in settings['plugins']
    assert c.post('/api/chat',json=chat(p,python=True)).status_code==403
    assert c.post('/api/plugins',json=MANIFEST).status_code==200


def test_restart_resumes_queued_but_never_replays_running(tmp_path,monkeypatch):
    monkeypatch.setattr(a,'DB',tmp_path/'restart.db');monkeypatch.setattr(a,'PASSWORD','test-password-long-enough')
    a.lock=asyncio.Lock();real=httpx.AsyncClient;generated=[]
    def handler(req):
        if req.url.path=='/api/tags':return httpx.Response(200,json={'models':[{'name':'fixture'}]})
        generated.append(json.loads(req.content))
        return httpx.Response(200,text=json.dumps({'done':True,'message':{'content':'recovered'}})+'\n')
    monkeypatch.setattr(a.httpx,'AsyncClient',lambda *args,**kw:real(transport=httpx.MockTransport(handler)))
    with TestClient(a.app) as c:
        c.auth=(a.USERNAME,a.PASSWORD);p=project(c)
        c.portal.call(a.lock.acquire)
        first=submit(c,p);wait(c,first,p,'running')
        second=submit(c,p)
        assert c.get('/api/runs/'+second['id'],params={'project_id':p}).json()['state']=='queued'
    a.lock=asyncio.Lock() # A new process has a new inference lock.
    with TestClient(a.app) as c:
        c.auth=(a.USERNAME,a.PASSWORD)
        assert c.get('/api/runs/'+first['id'],params={'project_id':p}).json()['state']=='interrupted'
        assert wait(c,second,p)['response']=='recovered'
        assert len(generated)==1
    assert not a.lock.locked()


def test_cancel_before_execution_first_step_does_not_replay_or_kill_worker(tmp_path,monkeypatch):
    import analysis_runs
    from contextlib import suppress
    monkeypatch.setattr(a,'DB',tmp_path/'cancel-boundary.db')
    with closing(a.db()) as db,db:
        now=time.time()
        for i in ('first','second'):
            db.execute('''INSERT INTO analysis_runs
                (id,request_key,fingerprint,project_id,request_json,plan_json,state,created,updated)
                VALUES (?,?,?,'personal',?,?,'queued',?,?)''',
                (i,i,i,json.dumps(chat('personal')),json.dumps({'instructions':'','enabled':[],'plugins':[],'history':[]}),now,now))
    executed=[]
    async def response(req,plan):
        async def stream():
            executed.append(True)
            yield json.dumps({'type':'delta','content':'second'})
            yield json.dumps({'type':'done','conversation_id':'saved','metrics':{}})
        return a.ChatStream(stream())
    manager=analysis_runs.Runs({**vars(a),'chat_response':response})
    async def scenario():
        worker=asyncio.create_task(manager.worker())
        await asyncio.sleep(0) # worker has created execution but execute has not taken its first step
        assert manager.current=='first'
        assert (await manager.cancel('first','personal'))['state']=='cancelled'
        for _ in range(100):
            if manager.get('second','personal')['state']=='completed':break
            await asyncio.sleep(.01)
        assert not worker.done()
        assert manager.get('first','personal')['state']=='cancelled'
        assert manager.get('second','personal')['state']=='completed'
        manager.stopping=True;worker.cancel()
        with suppress(asyncio.CancelledError):await worker
    asyncio.run(scenario())
    assert executed==[True]


def test_recent_history_snapshots_only_selected_pairs_and_reports_omissions(client,monkeypatch):
    c,calls=client;p=project(c)
    with closing(a.db()) as db,db:
        db.execute('INSERT INTO conversations VALUES (?,?,?,?)',('history','history','fixture',time.time()))
        import workspace_store
        workspace_store.attach(db,'conversation','history',p)
        for index in range(100):
            for role in ('user','assistant'):
                db.execute('INSERT INTO messages(conversation_id,role,content) VALUES (?,?,?)',('history',role,f'{index} '+('x'*100)))
    assert c.post('/api/runs',json={'request_key':'strict','chat':chat(p,conversation_id='history',context=2048,output_tokens=1024)}).status_code==413
    run=wait(c,submit(c,p,conversation_id='history',context=2048,output_tokens=1024,context_mode='recent'),p)
    assert 0<len(run['plan']['history'])<200
    assert run['plan']['history_omitted']==200-len(run['plan']['history'])
    assert run['evidence']['context']['omitted_messages']==run['plan']['history_omitted']
    assert run['plan']['history'][-1]['content'].startswith('99 ')
    with closing(a.db()) as db:assert db.execute("SELECT count(*) FROM messages WHERE conversation_id='history'").fetchone()[0]==202


def test_runner_client_records_artifact_digest(monkeypatch):
    import base64
    import hashlib
    import python_tools
    raw=b'synthetic forecast 42\n'
    base=httpx.AsyncClient
    def handler(request):
        assert request.url.path=='/run'
        return httpx.Response(200,json={'stdout':'42','stderr':'','exit_code':0,'timed_out':False,
            'artifacts':[{'name':'forecast.csv','size':len(raw),'data':base64.b64encode(raw).decode()}]})
    monkeypatch.setattr(python_tools,'SOCKET','/private/runner.sock')
    monkeypatch.setattr(python_tools.httpx,'AsyncClient',lambda *args,**kw:base(transport=httpx.MockTransport(handler)))
    result=asyncio.run(python_tools.run('print(42)',[]))
    assert result['artifacts'][0]['sha256']==hashlib.sha256(raw).hexdigest()


def test_chat_view_idempotency_and_compact_polling_are_project_scoped(client):
    c,calls=client;p=project(c)
    body={'request_key':'normal-chat','chat_view':True,'chat':chat(p)}
    first=c.post('/api/runs',json=body).json()
    assert first['chat_view'] is True
    assert c.post('/api/runs',json=body).json()['id']==first['id']
    assert c.post('/api/runs',json={**body,'chat_view':False}).status_code==409
    saved=wait(c,first,p)
    compact=c.get('/api/runs/'+first['id'],params={'project_id':p,'compact':True}).json()
    assert compact['state']=='completed' and compact['chat_view']
    assert compact['response']==saved['response'] and compact['evidence']==saved['evidence']
    assert 'events' not in compact and 'plan' not in compact
    assert c.get('/api/runs/'+first['id'],params={'compact':True}).status_code==404
    assert c.get('/api/runs',params={'project_id':p}).json()[0]['chat_view']
    second=c.post('/api/runs',json={'request_key':'follow-up','chat_view':True,
        'chat':chat(p,conversation_id=saved['conversation_id'],content='Follow up')}).json()
    follow=wait(c,second,p)
    assert follow['conversation_id']==saved['conversation_id']
    messages=c.get('/api/conversations/'+saved['conversation_id'],params={'project_id':p}).json()['messages']
    assert len(messages)==4 and messages[-2]['content']=='Follow up'


def test_new_v2_workspace_defaults_to_summary_without_rewriting_saved_policy(tmp_path, monkeypatch):
    import sqlite3
    import workspace_store
    monkeypatch.setenv('CREW_ENGINE', 'v2')
    with closing(sqlite3.connect(tmp_path/'fresh.sqlite')) as c:
        c.row_factory=sqlite3.Row
        workspace_store.schema(c)
        assert workspace_store.project(c)['settings']['context_mode']=='summary'
        assert workspace_store.create(c,'New V2 project')['settings']['context_mode']=='summary'
        c.commit()
    monkeypatch.setenv('CREW_ENGINE','v1')
    with closing(sqlite3.connect(tmp_path/'legacy.sqlite')) as c:
        c.row_factory=sqlite3.Row
        workspace_store.schema(c)
        assert workspace_store.project(c)['settings']['context_mode']=='strict'
        monkeypatch.setenv('CREW_ENGINE','v2')
        workspace_store.schema(c)
        assert workspace_store.project(c)['settings']['context_mode']=='strict'


def test_v1_turn_acceptance_binds_existing_v2_run_and_is_idempotent(client,monkeypatch):
    """The compatibility route must not create a second run or duplicate work."""
    import v1_migrations
    import workspace_store
    monkeypatch.setenv('CREW_ENGINE','v2')
    c,_=client
    p=project(c,'BAI ingress fixture')
    body={'request_key':'BAI acceptance fixture','chat':chat(
        p,execution_engine='v2',tool_mode='off')}
    first=c.post('/api/runs',json=body)
    assert first.status_code==200,first.text
    run=first.json()['id']
    second=c.post('/api/runs',json=body)
    assert second.status_code==200 and second.json()['id']==run
    changed=c.post('/api/runs',json={**body,'chat':{**body['chat'],'content':'Changed input'}})
    assert changed.status_code==409
    with closing(a.db()) as db:
        scope=workspace_store.host_v1_scope(db,p,a.USERNAME)
        accepted=v1_migrations.accepted_ref(db,scope,run)
        assert accepted is not None and accepted.run_id==run
        assert db.execute("SELECT count(*) FROM analysis_runs WHERE project_id=?",(p,)).fetchone()[0]==1
        assert db.execute("SELECT count(*) FROM bai_turn_requests WHERE project_id=?",(p,)).fetchone()[0]==1
        events=v1_migrations.read_events(db,accepted.scope,run)
        assert [(e.seq,e.type) for e in events]==[(1,'run.accepted')]
        assert all('Forecast synthetic attendance' not in e.safe_summary for e in events)


def test_v1_stale_conversation_ref_fails_runtime_preflight_without_provider(client):
    from fastapi import HTTPException
    from engine_v2 import runtime
    from task_state import conversation_version
    c,calls=client
    p=project(c,'Versioned context fixture')
    with closing(a.db()) as db,db:
        db.execute("INSERT INTO conversations VALUES ('versioned','Fixture','fixture',1)")
        a.workspace_store.attach(db,'conversation','versioned',p)
        db.execute("INSERT INTO messages(conversation_id,role,content) VALUES ('versioned','user','Initial')")
        expected=conversation_version(db,p,'versioned')
    req=a.Chat.model_validate(chat(p,conversation_id='versioned',execution_engine='v2'))
    plan={'files':[],'history_through':expected}
    runtime.validate_files(vars(a),req,plan)
    with closing(a.db()) as db,db:
        db.execute("INSERT INTO messages(conversation_id,role,content) VALUES ('versioned','user','Correction')")
    with pytest.raises(HTTPException) as exc:
        runtime.validate_files(vars(a),req,plan)
    assert exc.value.status_code==409
    assert calls==[]
