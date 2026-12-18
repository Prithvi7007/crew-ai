"""Regression for mixed conversation: model chooses tools; receipts govern final answers."""
import asyncio,json
import app as a
import model_backend
import research_chat
from test_research_api import research_client

def test_auto_web_result_cannot_be_replaced_with_a_capability_denial(research_client,monkeypatch):
    client,_=research_client
    monkeypatch.setattr(a,'lock',asyncio.Lock())
    queries=[];rounds=[]
    async def find(endpoint,query):
        queries.append(query)
        return [{'kind':'web','name':'Official forecast','url':'https://example.org',
                 'locator':'search excerpt','text':'Orlando: low 52 F.','retrieved':'fixture'}]
    async def stream(ollama,req,messages,**kwargs):
        names=[t['function']['name'] for t in kwargs.get('tools') or []]
        rounds.append(names)
        if req.content=='Hello':
            text='Hello!'
        elif not names:
            text='Orlando has a forecast low of 52 F [W1].'
        elif not any(m.get('tool_name')=='search_web' for m in messages):
            assert 'search_web' in names
            yield {'type':'model_result','text':'','tool_calls':[{'function':{
                'name':'search_web','arguments':{'query':'Orlando weather'}}}],'metrics':{},'done_reason':'stop'}
            return
        else:
            text="I don't have access to web search."
        yield {'type':'delta','content':text}
        yield {'type':'model_result','text':text,'tool_calls':[],'metrics':{},'done_reason':'stop'}
    monkeypatch.setattr(research_chat,'search',find)
    monkeypatch.setattr(model_backend,'stream_turn',stream)
    response=client.post('/api/chat',json={'model':'test','content':'What is the weather today in Orlando?',
                         'tool_mode':'auto','context':8192})
    events=[json.loads(x) for x in response.text.splitlines()]
    assert events[-1]['type']=='done',events
    text=''.join(x['content'] for x in events if x['type']=='delta')
    assert '52 F [W1]' in text and "don't have access" not in text
    cid=events[-1]['conversation_id']
    result=client.get('/api/conversations/'+cid).json()['messages'][-1]
    assert result['content']==text
    assert result['evidence']['semantic_routing']['selected']==['search_web']
    assert queries==['Orlando weather']
    assert rounds[-1]==[] # correction must not re-dispatch
    response=client.post('/api/chat',json={'model':'test','content':'Hello','conversation_id':cid,
                         'tool_mode':'auto','context':8192})
    assert json.loads(response.text.splitlines()[-1])['type']=='done'
    assert queries==['Orlando weather']

def test_installed_plugin_is_discoverable_and_executable_without_core_routing(research_client,monkeypatch):
    import plugin_registry,python_tools
    client,_=research_client
    monkeypatch.setattr(a,'lock',asyncio.Lock())
    manifest={'id':'inventory','version':'1.0.0','name':'Inventory','description':'Count stock',
              'parameters':{'type':'object','properties':{'sku':{'type':'string'}},'required':['sku'],'additionalProperties':False},
              'code':'print("inventory: 7")'}
    installed=client.post('/api/plugins',json=manifest).json()
    name=plugin_registry.tool_name(installed)
    assert client.patch('/api/projects/personal',json={'settings':{'plugins':[installed['key']]}}).status_code==200
    ran=[]
    async def ready():return True
    async def run(code,files):
        ran.append((code,json.loads(files[-1]['data'])))
        return {'code':code,'stdout':'inventory: 7','stderr':'','exit_code':0,'timed_out':False,'truncated':False,'artifacts':[]}
    async def stream(ollama,req,messages,**kwargs):
        names=[t['function']['name'] for t in kwargs.get('tools') or []]
        if not any(m.get('tool_name')==name for m in messages):
            assert names==[name]
            yield {'type':'model_result','text':'','tool_calls':[{'function':{'name':name,'arguments':{'sku':'A'}}}],'metrics':{},'done_reason':'stop'}
        else:
            yield {'type':'delta','content':'7 units.'}
            yield {'type':'model_result','text':'7 units.','tool_calls':[],'metrics':{},'done_reason':'stop'}
    monkeypatch.setattr(python_tools,'ready',ready);monkeypatch.setattr(python_tools,'run',run)
    monkeypatch.setattr(model_backend,'stream_turn',stream)
    response=client.post('/api/chat',json={'model':'test','content':'How many A units do we have?','tool_mode':'auto','context':8192})
    events=[json.loads(x) for x in response.text.splitlines()]
    assert events[-1]['type']=='done',events
    assert ran==[(manifest['code'],{'sku':'A'})]
    result=client.get('/api/conversations/'+events[-1]['conversation_id']).json()['messages'][-1]
    assert result['evidence']['runtime_receipts']==[{'tool':name,'status':'verified','source_labels':[]}]
    assert result['evidence']['semantic_routing']['selected']==[name]

def test_explicit_search_receipt_is_reused_without_duplicate_retrieval(research_client,monkeypatch):
    client,_=research_client
    monkeypatch.setattr(a,'lock',asyncio.Lock())
    calls=[]
    async def find(endpoint,query):
        calls.append(query)
        return [{'kind':'web','name':'Forecast','url':'https://example.org','locator':'search excerpt',
                 'text':'Low of 52 F.','retrieved':'fixture'}]
    async def stream(ollama,req,messages,**kwargs):
        text="No web access." if kwargs.get('tools') else 'Low of 52 F [W1].'
        yield {'type':'delta','content':text}
        yield {'type':'model_result','text':text,'tool_calls':[],'metrics':{},'done_reason':'stop'}
    monkeypatch.setattr(research_chat,'search',find)
    monkeypatch.setattr(model_backend,'stream_turn',stream)
    prompt='Search the web for Orlando weather today'
    response=client.post('/api/chat',json={'model':'test','content':prompt,'tool_mode':'auto','context':8192})
    out=[json.loads(x) for x in response.text.splitlines()]
    assert out[-1]['type']=='done',out
    assert ''.join(x['content'] for x in out if x['type']=='delta')=='Low of 52 F [W1].'
    assert calls==[prompt]


def test_mixed_tool_answer_cannot_cite_failed_connector_as_evidence(research_client,monkeypatch):
    import github_tools
    client,_=research_client
    monkeypatch.setattr(a,'lock',asyncio.Lock())
    monkeypatch.setenv('CREW_GITHUB_READ_TOKEN','fixture-token')
    monkeypatch.setenv('CREW_GITHUB_PROJECT_REPOS',json.dumps({'personal':['owner/repo']}))
    assert client.patch('/api/projects/personal',json={'settings':{'plugins':['web','github']}}).status_code==200
    calls=[]
    async def find(endpoint,query):
        calls.append('web')
        return [{'kind':'web','name':'Official report','url':'https://example.org','locator':'search excerpt','text':'Status: stable.','retrieved':'fixture'}]
    async def read(args,project,repos):
        calls.append('github')
        return {'error':'Connector unavailable.'}
    async def stream(ollama,req,messages,**kwargs):
        names=[t['function']['name'] for t in kwargs.get('tools') or []]
        if names and not any(m.get('role')=='tool' for m in messages):
            assert set(names)=={'search_web','github_read'}
            yield {'type':'model_result','text':'','tool_calls':[
                {'function':{'name':'search_web','arguments':{'query':'status update'}}},
                {'function':{'name':'github_read','arguments':{'operation':'repositories'}}}], 'metrics':{},'done_reason':'stop'}
            return
        text='Fabricated repository evidence [W1, G1].' if names else 'Status is stable [W1]; repository access failed.'
        yield {'type':'delta','content':text}
        yield {'type':'model_result','text':text,'tool_calls':[],'metrics':{},'done_reason':'stop'}
    monkeypatch.setattr(research_chat,'search',find);monkeypatch.setattr(github_tools,'execute',read)
    monkeypatch.setattr(model_backend,'stream_turn',stream)
    out=[json.loads(x) for x in client.post('/api/chat',json={'model':'test','content':'Any updates today?','tool_mode':'auto','context':8192}).text.splitlines()]
    assert out[-1]['type']=='done',out
    answer=''.join(x['content'] for x in out if x['type']=='delta')
    assert answer=='Status is stable [W1]; repository access failed.'
    assert calls==['web','github']
    evidence=client.get('/api/conversations/'+out[-1]['conversation_id']).json()['messages'][-1]['evidence']
    assert evidence['runtime_receipts'][1]=={'tool':'github_read','status':'failed','source_labels':['G1']}
    assert evidence['source_grounding']['repairs']==1


def test_budget_synthesis_rejects_invented_source_citation(research_client,monkeypatch):
    client,_=research_client
    monkeypatch.setattr(a,'lock',asyncio.Lock())
    monkeypatch.setattr(research_chat,'MAX_CALLS',1)
    assert client.patch('/api/projects/personal',json={'settings':{'plugins':['web']}}).status_code==200
    calls=[]
    async def find(endpoint,query):
        calls.append(query)
        return [{'kind':'web','name':'Official report','url':'https://example.org','locator':'search excerpt','text':'Status: stable.','retrieved':'fixture'}]
    async def stream(ollama,req,messages,**kwargs):
        if kwargs.get('tools'):
            yield {'type':'model_result','text':'','tool_calls':[{'function':{'name':'search_web','arguments':{'query':'status update'}}}], 'metrics':{},'done_reason':'stop'}
            return
        text='Fabricated result [W1, Z9].'
        yield {'type':'delta','content':text}
        yield {'type':'model_result','text':text,'tool_calls':[],'metrics':{},'done_reason':'stop'}
    monkeypatch.setattr(research_chat,'search',find);monkeypatch.setattr(model_backend,'stream_turn',stream)
    out=[json.loads(x) for x in client.post('/api/chat',json={'model':'test','content':'Any updates today?','tool_mode':'auto','context':8192}).text.splitlines()]
    assert out[-1]['type']=='done',out
    answer=''.join(x['content'] for x in out if x['type']=='delta')
    assert 'Fabricated result' not in answer and 'Z9' not in answer
    assert '[W1]' in answer and 'Status: stable.' in answer
    assert calls==['status update']
    evidence=client.get('/api/conversations/'+out[-1]['conversation_id']).json()['messages'][-1]['evidence']
    assert evidence['source_grounding']=={'status':'source_fallback','labels':['W1'],'repairs':0,'stage':'budget_synthesis'}


def test_v1_permission_contract_rechecks_live_project_grant(research_client,monkeypatch):
    from contextlib import closing
    import runtime_permissions
    import workspace_store
    client,_=research_client
    monkeypatch.setattr(a,'lock',asyncio.Lock())
    assert client.patch('/api/projects/personal',json={'settings':{'plugins':['web']}}).status_code==200
    attempted=[]
    async def find(endpoint,query):
        attempted.append(query)
        raise AssertionError('Revoked grant must never dispatch')
    async def stream(ollama,req,messages,**kwargs):
        assert req._plan['permission_contract']==runtime_permissions.VERSION
        if not any(m.get('tool_name')=='search_web' for m in messages):
            assert 'search_web' in [s['function']['name'] for s in kwargs['tools']]
            with closing(a.db()) as c,c:
                settings=workspace_store.project(c,'personal')['settings']
                settings['plugins']=[]
                c.execute('UPDATE projects SET settings=? WHERE id=?',(json.dumps(settings),'personal'))
            yield {'type':'model_result','text':'','tool_calls':[{'function':{
                'name':'search_web','arguments':{'query':'Orlando weather'}}}],
                'metrics':{},'done_reason':'stop'}
            return
        text='I could not retrieve verified weather information.'
        yield {'type':'delta','content':text}
        yield {'type':'model_result','text':text,'tool_calls':[],'metrics':{},'done_reason':'stop'}
    monkeypatch.setattr(research_chat,'search',find)
    monkeypatch.setattr(model_backend,'stream_turn',stream)
    response=client.post('/api/chat',json={'model':'test','content':'What is the weather today in Orlando?',
                                          'tool_mode':'auto','context':8192})
    events=[json.loads(x) for x in response.text.splitlines()]
    assert events[-1]['type']=='done',events
    assert attempted==[]
    msg=client.get('/api/conversations/'+events[-1]['conversation_id']).json()['messages'][-1]
    assert any('grant_revoked' in w for w in msg['evidence']['warnings'])


def test_python_grant_revoked_during_readiness_never_dispatches(research_client,monkeypatch):
    from contextlib import closing
    import python_tools
    import workspace_store
    client,_=research_client
    monkeypatch.setattr(a,'lock',asyncio.Lock())
    assert client.patch('/api/projects/personal',json={'settings':{'plugins':['python']}}).status_code==200
    calls=[]
    async def ready():
        # The first authorization check has succeeded. Revocation occurs
        # while the asynchronous readiness check yields to the scheduler.
        await asyncio.sleep(0)
        with closing(a.db()) as c,c:
            settings=workspace_store.project(c,'personal')['settings']
            settings['plugins']=[]
            c.execute('UPDATE projects SET settings=? WHERE id=?',(json.dumps(settings),'personal'))
        calls.append('ready')
        return True
    async def run(*args):
        calls.append('run')
        raise AssertionError('Revoked Python must not execute')
    async def stream(ollama,req,messages,**kwargs):
        if not any(m.get('tool_name')=='run_python' for m in messages):
            assert not req.python
            assert 'run_python' in [s['function']['name'] for s in kwargs['tools']]
            yield {'type':'model_result','text':'','tool_calls':[{'function':{
                'name':'run_python','arguments':{'code':'print(7)'}}}],'metrics':{},'done_reason':'stop'}
            return
        text='I could not execute that calculation.'
        yield {'type':'delta','content':text}
        yield {'type':'model_result','text':text,'tool_calls':[],'metrics':{},'done_reason':'stop'}
    monkeypatch.setattr(python_tools,'ready',ready)
    monkeypatch.setattr(python_tools,'run',run)
    monkeypatch.setattr(model_backend,'stream_turn',stream)
    response=client.post('/api/chat',json={'model':'test','content':'Tell me something interesting.',
                                          'tool_mode':'auto','context':8192})
    events=[json.loads(x) for x in response.text.splitlines()]
    assert events[-1]['type']=='done',events
    assert calls==['ready']
    msg=client.get('/api/conversations/'+events[-1]['conversation_id']).json()['messages'][-1]
    assert any('grant_revoked' in warning for warning in msg['evidence']['warnings'])
    assert not msg['evidence']['python']


def test_explicit_prefetch_rejects_revoked_or_missing_frozen_grant(research_client,monkeypatch):
    from contextlib import closing
    from fastapi import HTTPException
    import pytest
    import workspace_store
    client,_=research_client
    attempted=[]
    async def search(*args):
        attempted.append(args)
        raise AssertionError('Unauthorized explicit prefetch must not dispatch')
    monkeypatch.setattr(research_chat,'search',search)
    async def check():
        for revoke in (False,True):
            with closing(a.db()) as c,c:
                settings=workspace_store.project(c,'personal')['settings']
                settings['plugins']=['web']
                c.execute('UPDATE projects SET settings=? WHERE id=?',(json.dumps(settings),'personal'))
            req=a.Chat(model='test',content='Search the web for Orlando weather',web_search=True,context=8192)
            plan=await a.validate_chat(req)
            assert 'web' in plan['enabled'] and plan['permission_contract']==1
            req._plan=plan
            if revoke:
                with closing(a.db()) as c,c:
                    settings=workspace_store.project(c,'personal')['settings']
                    settings['plugins']=[]
                    c.execute('UPDATE projects SET settings=? WHERE id=?',(json.dumps(settings),'personal'))
            else:
                plan['enabled']=[]
            with closing(a.db()) as c,pytest.raises(HTTPException) as error:
                await research_chat.prepare(req,c,[])
            assert error.value.status_code==403
    client.portal.call(check)
    assert attempted==[]


def test_auto_progress_continues_beyond_old_round_and_tool_budgets(research_client,monkeypatch):
    client,_=research_client
    monkeypatch.setattr(a,'lock',asyncio.Lock())
    monkeypatch.delenv('CREW_PYTHON_CALLS',raising=False)
    monkeypatch.delenv('CREW_EXECUTION_POLICY',raising=False)
    assert client.patch('/api/projects/personal',json={'settings':{'plugins':['web']}}).status_code==200
    calls=[]
    async def find(endpoint,query):
        calls.append(query)
        return [{'kind':'web','name':'Fixture','url':'https://example.org','locator':'excerpt','text':'Result '+query}]
    async def stream(ollama,req,messages,**kwargs):
        if len(calls)<12 and kwargs.get('tools'):
            yield {'type':'model_result','text':'','tool_calls':[{'function':{'name':'search_web','arguments':{'query':'distinct query '+str(len(calls))}}}],'metrics':{},'done_reason':'stop'}
            return
        text='Completed research [W1].'
        yield {'type':'delta','content':text}
        yield {'type':'model_result','text':text,'tool_calls':[],'metrics':{},'done_reason':'stop'}
    monkeypatch.setattr(research_chat,'search',find)
    monkeypatch.setattr(model_backend,'stream_turn',stream)
    response=client.post('/api/chat',json={'model':'test','content':'Find relevant results','tool_mode':'auto','context':8192})
    events=[json.loads(x) for x in response.text.splitlines()]
    assert events[-1].get('type')=='done',events
    assert len(calls)==12
    result=client.get('/api/conversations/'+events[-1]['conversation_id']).json()['messages'][-1]
    budget=result['evidence']['execution']
    assert budget['model_limit'] is None and budget['limits']['web'] is None
    assert budget['used']['web']==12
