import asyncio,json,time
from contextlib import closing
import httpx,pytest
from fastapi.testclient import TestClient
import app as a
import agent_workflow as w
import python_tools
import research_chat
import memory_store

@pytest.fixture
def client(tmp_path,monkeypatch):
    monkeypatch.setattr(a,'DB',tmp_path/'chat.db');monkeypatch.setattr(a,'PASSWORD','test-password-long-enough');a.lock=asyncio.Lock()
    calls=[];python=[];search=[];control={'mode':'python'};real=httpx.AsyncClient
    def provider(request):
        if request.url.path=='/api/tags':return httpx.Response(200,json={'models':[{'name':'fixture'}]})
        if request.url.path=='/api/show':return httpx.Response(200,json={'model_info':{'general.architecture':'qwen4','qwen4.context_length':262144},'parameters':'num_ctx 32768'})
        body=json.loads(request.content);calls.append(body);results=[m for m in body['messages'] if m['role']=='tool']
        if control['mode']=='timeout':raise httpx.ReadTimeout('PRIVATE transport detail')
        if control['mode']=='reject':return httpx.Response(400,json={'error':'PRIVATE server response'})
        if control['mode']=='repair' and not results:call={'function':{'name':'run_python','arguments':{'code':''}}}
        elif control['mode']=='search' and not results:call={'function':{'name':'search_web','arguments':{'query':'official weekly attendance definition'}}}
        elif not results or (control['mode']=='repair' and len(results)==1):call={'function':{'name':'run_python','arguments':{'code':'print(42)'}}}
        else:call=None
        event={'message':{'tool_calls':[call]} if call else {'content':'The verified result is 42.'},'done':True,'eval_count':5}
        return httpx.Response(200,text=json.dumps(event)+'\n')
    monkeypatch.setattr(a.httpx,'AsyncClient',lambda *args,**kwargs:real(transport=httpx.MockTransport(provider)))
    async def ready():return True
    async def run(code,inputs):python.append(code);return {'code':code,'stdout':'42','stderr':'','exit_code':0,'timed_out':False,'truncated':False,'artifacts':[]}
    async def find(endpoint,query):
        search.append(query);return [{'kind':'web','name':'Synthetic official source','url':'https://example.org','locator':'search excerpt','text':'Weekly attendance counts visits.','retrieved':'2026-12-12'}]
    monkeypatch.setattr(python_tools,'ready',ready);monkeypatch.setattr(python_tools,'run',run);monkeypatch.setattr(research_chat,'search',find)
    with TestClient(a.app) as c:
        c.auth=(a.USERNAME,a.PASSWORD);yield c,calls,python,search,control
    assert not a.lock.locked() and not a.chat_requests

def wait(c,r,state='completed'):
    for _ in range(200):
        item=c.get('/api/runs/'+r['id']).json()
        if item['state']==state:return item
        if item['state'] in {'failed','cancelled','interrupted'} and state=='completed':pytest.fail(str(item))
        time.sleep(.01)
    pytest.fail(str(item))

def submit(c,**body):
    r=c.post('/api/runs',json={'request_key':str(time.time_ns()),'chat':{'model':'fixture','content':'Calculate 6*7',**body}})
    assert r.status_code==200,r.text;return r.json()

def test_graph_runs_python_once_records_receipt_and_saves_memory_evidence(client):
    c,calls,ran,_,_=client;run=wait(c,submit(c,python=True))
    assert run['workflow']=='langgraph' and ran==['print(42)']
    assert run['evidence']['python'][0]['stdout']=='42' and 'plan' in run['evidence']
    assert run['progress']=='Saving response and memory' and run['metrics']['tokens']==10
    assert c.post('/api/runs/'+run['id']+'/resume').status_code==409
    with closing(a.db()) as db:assert db.execute('SELECT count(*) FROM tool_operations').fetchone()[0]==1


@pytest.mark.parametrize('engine',['v1','v2'])
def test_committed_run_never_projects_stale_generation_before_event_flush(client,engine):
    # Reproduce the actual commit/stream-buffer race without timing or model calls.
    from engine_v2.workflow import VERSION as V2_VERSION
    c,calls,ran,_,_=client
    rid='committed-before-flush';cid='committed-conversation'
    plan={'workflow_version':w.VERSION} if engine=='v1' else {'engine':'v2','workflow_version':V2_VERSION}
    metrics=json.dumps({'tokens':10})
    with closing(a.db()) as db,db:
        db.execute('INSERT INTO conversations VALUES (?,?,?,?)',(cid,'Synthetic','fixture',0))
        mid=db.execute("INSERT INTO messages(conversation_id,role,content) VALUES (?,'assistant','verified answer')",(cid,)).lastrowid
        db.execute("INSERT INTO analysis_runs(id,request_key,fingerprint,project_id,request_json,plan_json,state,conversation_id,created,updated,application_revision) VALUES (?,?,?,?,?,?,'running',?,0,0,?)",
                   (rid,rid,'fixture','personal',a.Chat(model='fixture',content='Synthetic').model_dump_json(),json.dumps(plan),cid,a.REVISION))
        events=[{'type':'workflow','step':'Generating response'},{'type':'model_progress','stage':'generating'}]
        db.executemany('INSERT INTO analysis_events VALUES (?,?,?)',[(rid,i,json.dumps(e)) for i,e in enumerate(events,1)])
    active=c.get('/api/runs/'+rid).json()
    assert active['progress']=='Generating response' and active['model_progress']['stage']=='generating'
    with closing(a.db()) as db,db:
        db.execute('INSERT INTO run_commits VALUES (?,?,?,?)',(rid,cid,mid,metrics))
        db.execute("UPDATE analysis_runs SET state='completed',response='verified answer',metrics_json=? WHERE id=?",(metrics,rid))
    # The final workflow event intentionally has not yet been flushed.
    for compact in (False,True):
        data=c.get('/api/runs/'+rid,params={'compact':compact}).json()
        assert data['state']=='completed' and data['progress']=='Saving response and memory'
        assert data['model_progress'] is None and data['metrics']['tokens']==10
        assert data['activity']==[{'seq':1,'step':'Generating response'}] and data['last_seq']==2
        assert data['response']=='verified answer'
    with closing(a.db()) as db,db:
        db.execute('INSERT INTO analysis_events VALUES (?,?,?)',(rid,3,json.dumps({'type':'workflow','step':'Saving response and memory'})))
    final=c.get('/api/runs/'+rid).json()
    assert final['progress']=='Saving response and memory' and final['last_seq']==3
    assert not calls and not ran

def test_bad_arguments_are_repaired_without_dispatching_invalid_code(client):
    c,calls,ran,_,control=client;control['mode']='repair';run=wait(c,submit(c,python=True))
    assert ran==['print(42)'] and len(calls)==3
    assert 'rejected before execution' in run['evidence']['warnings'][0]

def test_search_can_refine_query_and_retains_attributable_results(client):
    c,calls,ran,queries,control=client;control['mode']='search';run=wait(c,submit(c,web_search=True))
    assert queries==['Calculate 6*7','official weekly attendance definition'] and not ran
    assert [s['label'] for s in run['evidence']['sources']]==['W1','W2']
    assert all(t['function']['name']=='search_web' for t in calls[0]['tools'])

def test_disabled_tool_never_dispatches(client):
    c,_,ran,_,_=client;run=wait(c,submit(c),state='failed')
    assert ran==[]
    with closing(a.db()) as db:assert db.execute('SELECT count(*) FROM tool_operations').fetchone()[0]==0

async def paused():
    req=a.Chat(model='fixture',content='Compute 42',python=True);plan=await a.validate_chat(req)
    plan.update(workflow_version=1,conversation_id='resume-conversation',history=[],history_omitted=0,history_through=0)
    with closing(a.db()) as db,db:
        db.execute('''INSERT INTO analysis_runs(id,request_key,fingerprint,project_id,request_json,plan_json,state,created,updated,application_revision)
            VALUES('paused','paused','fixture','personal',?,?,'interrupted',0,0,?)''',(req.model_dump_json(),json.dumps(plan),a.REVISION))
    graph=w.build(vars(a),req,plan,'paused',a.app.state.analysis_runs.saver)
    async for _ in graph.astream({},w.config('paused'),stream_mode='custom',durability='sync',interrupt_after=['tools']):pass

def test_explicit_resume_uses_saved_steps_and_same_run_after_project_ownership_check(client):
    c,_,ran,_,_=client;c.portal.call(paused)
    other=c.post('/api/projects',json={'name':'Other'}).json()['id']
    assert c.post('/api/runs/paused/resume',params={'project_id':other}).status_code==404
    assert c.get('/api/runs/paused').json()['resumable']
    assert c.post('/api/runs/paused/resume').status_code==200
    run=wait(c,{'id':'paused'});assert run['conversation_id']=='resume-conversation' and ran==['print(42)']
    with closing(a.db()) as db:assert db.execute('SELECT count(*) FROM messages').fetchone()[0]==2

def test_forgetting_memory_prevents_using_an_old_checkpoint(client):
    c,_,ran,_,_=client;c.portal.call(paused)
    c.post('/api/memory',json={'key':'fact','text':'New corrected fact'})
    r=c.post('/api/runs/paused/resume');assert r.status_code==409 and 'memory changed' in r.text.lower()
    assert ran==['print(42)']


def test_model_timeout_persists_specific_failure_without_dispatching_tools(client):
    c,calls,ran,_,control=client;control['mode']='timeout'
    run=wait(c,submit(c,python=True),state='interrupted')
    assert 'ReadTimeout' in run['error'] and 'PRIVATE' not in run['error']
    failures=[e for e in run['events'] if e['type']=='model_failure']
    assert len(failures)==1 and failures[0]['kind']=='ReadTimeout'
    assert failures[0]['recoverable'] and len(calls)==1 and not ran
    assert any(e['type']=='model_progress' for e in run['events'])


def test_nonretryable_http_status_is_not_disguised_as_connection_failure(client):
    c,calls,ran,_,control=client;control['mode']='reject'
    run=wait(c,submit(c,python=True),state='failed')
    assert 'HTTP 400' in run['error'] and 'PRIVATE' not in run['error']
    assert not run['resumable'] and len(calls)==1 and not ran


def test_tool_budget_exhaustion_preserves_failed_python_and_partial_turn(client,monkeypatch):
    c,_,ran,_,_=client
    import model_backend
    monkeypatch.setattr(research_chat,'MAX_CALLS',1)
    async def stream(*args,**kwargs):
        if kwargs.get('format_schema'):
            yield {'type':'model_result','text':'{"memories":[]}','tool_calls':[],'metrics':{},'done_reason':'stop'}
        else:
            yield {'type':'model_result','text':'','tool_calls':[{'function':{'name':'run_python','arguments':{'code':'save_chart()'}}}],'metrics':{},'done_reason':'tool_calls'}
    async def fail(code,inputs):
        ran.append(code)
        return {'code':code,'stdout':'','stderr':'FileNotFoundError: chart.png','exit_code':1,'timed_out':False,'truncated':False,'artifacts':[]}
    monkeypatch.setattr(model_backend,'stream_turn',stream)
    monkeypatch.setattr(python_tools,'run',fail)
    run=wait(c,submit(c,python=True))
    assert ran==['save_chart()']
    assert 'budget reached' in run['response'] and '1 failed' in run['response']
    assert run['evidence']['python'][0]['exit_code']==1
    assert run['metrics']['done_reason']=='tool_budget'
    saved=c.get('/api/conversations/'+run['conversation_id']).json()['messages'][-1]
    assert saved['content']==run['response'] and saved['evidence']['python'][0]['stderr'].startswith('FileNotFoundError')


def test_research_and_python_have_independent_budgets_and_workspace(client,monkeypatch):
    import base64,hashlib,model_backend
    c,_,ran,queries,_=client
    steps=[]
    raw=b'amount\n42\n'
    artifact={'name':'data.csv','size':len(raw),'data':base64.b64encode(raw).decode(),'sha256':hashlib.sha256(raw).hexdigest()}
    async def stream(*args,**kwargs):
        messages=args[2]
        if kwargs.get('format_schema'):
            yield {'type':'model_result','text':'{"memories":[]}','tool_calls':[],'metrics':{},'done_reason':'stop'}
            return
        results=[m for m in messages if m['role']=='tool']
        steps.append(len(results))
        if len(results)<4:
            name='search_web';args={'query':'distinct source '+str(len(results))}
        elif len(results)==4:
            name='run_python';args={'code':'create_data()'}
        elif len(results)==5:
            assert 'generated-1-data.csv' in results[-1]['content']
            name='run_python';args={'code':'read_data()'}
        else:
            yield {'type':'delta','content':'Verified result: 42'}
            yield {'type':'model_result','text':'Verified result: 42','tool_calls':[],'metrics':{},'done_reason':'stop'}
            return
        yield {'type':'model_result','text':'','tool_calls':[{'function':{'name':name,'arguments':args}}],
               'metrics':{},'done_reason':'tool_calls'}
    async def run(code,inputs):
        ran.append(code)
        if code=='read_data()':
            assert inputs==[{'name':'generated-1-data.csv','data':raw}]
        return {'code':code,'stdout':'42','stderr':'','exit_code':0,'timed_out':False,'truncated':False,
                'artifacts':[artifact] if code=='create_data()' else []}
    monkeypatch.setattr(model_backend,'stream_turn',stream)
    monkeypatch.setattr(python_tools,'run',run)
    run=wait(c,submit(c,python=True,web_search=True,context=32768,content='Research and analyze data'))
    assert ran==['create_data()','read_data()'] and len(queries)==5
    assert run['response']=='Verified result: 42'
    budget=run['evidence']['execution']
    assert budget['used']['web']==5 and budget['used']['python']==2
    assert budget['limits']['web']==10 and budget['limits']['python']==8


def test_identical_failed_code_is_not_dispatched_twice(client,monkeypatch):
    import model_backend
    c,_,ran,_,_=client
    async def stream(*args,**kwargs):
        if kwargs.get('format_schema'):
            yield {'type':'model_result','text':'{"memories":[]}','tool_calls':[],'metrics':{},'done_reason':'stop'}
            return
        if not kwargs.get('tools'):
            yield {'type':'model_result','text':'Could not finish the calculation.','tool_calls':[],'metrics':{},'done_reason':'stop'}
            return
        yield {'type':'model_result','text':'','tool_calls':[{'function':{'name':'run_python','arguments':{'code':'bad()'}}}],
               'metrics':{},'done_reason':'tool_calls'}
    async def fail(code,inputs):
        ran.append(code)
        return {'code':code,'stdout':'','stderr':'NameError: bad','exit_code':1,'timed_out':False,'truncated':False,'artifacts':[]}
    monkeypatch.setattr(model_backend,'stream_turn',stream)
    monkeypatch.setattr(python_tools,'run',fail)
    run=wait(c,submit(c,python=True,context=8192))
    assert ran==['bad()']
    assert run['evidence']['execution']['repairs']==2
    assert 'Could not finish the calculation.' in run['response']
    assert '1 failed' in run['response']
    assert any('Identical previously failed' in w for w in run['evidence']['warnings'])
