"""Read-only GitHub connector permission, redaction and shared-graph checks."""
import asyncio
import base64
import json
import httpx
import pytest
import github_tools
import model_backend
import research_chat
from test_research_api import research_client

TOKEN='fixture-github-token-never-in-output'

@pytest.fixture
def configured(monkeypatch):
    monkeypatch.setenv('CREW_GITHUB_READ_TOKEN',TOKEN)
    monkeypatch.setenv('CREW_GITHUB_PROJECT_REPOS',json.dumps({'personal':['owner/repo'],'other':['owner/other']}))

def execute(args,project='personal',frozen=None):
    return asyncio.run(github_tools.execute(args,project,frozen if frozen is not None else ['owner/repo']))

def test_configured_allowlist_and_read_only(configured,monkeypatch):
    calls=[]
    async def request(endpoint,params,token):
        calls.append((endpoint,params,token))
        return {'type':'file','encoding':'base64','sha':'a'*40,'content':base64.b64encode(('hello '+TOKEN).encode()).decode()}
    monkeypatch.setattr(github_tools,'request',request)
    assert execute({'operation':'repositories'})=={'repositories':['owner/repo'],'scope_status':'configured_only'}
    for args in (
        {'operation':'file','repository':'owner/other','path':'README.md'},
        {'operation':'file','repository':'owner/repo','path':'../secret'},
        {'operation':'file','repository':'owner/repo','path':'README.md','ref':'../bad'},
        {'operation':'write','repository':'owner/repo','path':'README.md'},
        {'operation':'file','repository':'owner/repo','path':'README.md','url':'https://example.org'},
    ):
        assert 'error' in execute(args)
    assert calls==[]
    result=execute({'operation':'file','repository':'owner/repo','path':'src/main.py','ref':'main'})
    assert result['text']=='hello [REDACTED]'
    assert TOKEN not in json.dumps(result)
    assert calls==[('/repos/owner/repo/contents/src/main.py',{'ref':'main'},TOKEN)]
    assert 'error' in execute({'operation':'repositories'},project='other')
    monkeypatch.setenv('CREW_GITHUB_PROJECT_REPOS','{}')
    assert 'error' in execute({'operation':'file','repository':'owner/repo','path':'README.md'})
    assert len(calls)==1

def test_http_fixed_host_get_and_no_redirect(configured,monkeypatch):
    seen=[]
    def handler(req):
        seen.append(req)
        return httpx.Response(302,headers={'Location':'https://example.org/secret'})
    original=httpx.AsyncClient
    monkeypatch.setattr(github_tools.httpx,'AsyncClient',lambda **kw:original(transport=httpx.MockTransport(handler),**kw))
    result=execute({'operation':'directory','repository':'owner/repo'})
    assert 'HTTP 302' in result['error']
    assert len(seen)==1
    assert seen[0].method=='GET' and seen[0].url.host=='api.github.com'
    assert seen[0].headers['authorization']=='Bearer '+TOKEN

def test_no_grant_no_tools_and_graph_receipt(research_client,configured,monkeypatch):
    client,_=research_client
    payload={'model':'test','content':'Read README.md','context':8192,'execution_engine':'graph','github':True}
    assert client.post('/api/chat',json=payload).status_code==403
    assert client.patch('/api/projects/personal',json={'settings':{'plugins':['github']}}).status_code==200
    received=[]
    async def request(endpoint,params,token):
        return {'type':'file','encoding':'base64','sha':'b'*40,'content':base64.b64encode(b'fixture repository read').decode()}
    async def model(ollama,req,messages,*,tools=None,output_tokens=None,format_schema=None,think=None,on_progress=None):
        if format_schema:
            yield {'type':'model_result','text':'{"memories":[]}','tool_calls':[],'metrics':{},'done_reason':'stop'}
        elif any(m['role']=='tool' for m in messages):
            assert any('fixture repository read' in m['content'] for m in messages if m['role']=='tool')
            yield {'type':'delta','content':'Read verified source [G1].'}
            yield {'type':'model_result','text':'Read verified source [G1].','tool_calls':[],'metrics':{},'done_reason':'stop'}
        else:
            received.extend(t['function']['name'] for t in tools or [])
            yield {'type':'model_result','text':'','tool_calls':[{'function':{'name':'github_read','arguments':{'operation':'file','repository':'owner/repo','path':'README.md'}}}],'metrics':{},'done_reason':'stop'}
    monkeypatch.setattr(github_tools,'request',request)
    monkeypatch.setattr(model_backend,'stream_turn',model)
    response=client.post('/api/chat',json=payload)
    assert response.status_code==200
    events=[json.loads(line) for line in response.text.splitlines()]
    assert events[-1]['type']=='done',events
    assert received==['github_read']
    assert TOKEN not in response.text
    saved=client.get('/api/conversations/'+events[-1]['conversation_id']).json()['messages'][-1]
    assert any(s['kind']=='github' and s['label']=='G1' for s in saved['evidence']['sources'])
    assert TOKEN not in json.dumps(saved)

def test_schema_is_absent_without_frozen_grant():
    from types import SimpleNamespace
    req=SimpleNamespace(python=False,web_search=False,file_ids=[])
    assert research_chat.tool_schemas(req,{'enabled':['github'],'plugins':[]})==[]
    assert research_chat.tool_schemas(req,{'enabled':['github'],'plugins':[],'github_repos':['owner/repo']})==[github_tools.TOOL]


def test_conversation_github_followups_revalidate_and_record_fresh_evidence(research_client,configured,monkeypatch):
    import app as a
    client,_=research_client
    monkeypatch.setattr(a,'lock',asyncio.Lock())
    assert client.patch('/api/projects/personal',json={'settings':{'plugins':['github'],'memory_mode':'explicit'}}).status_code==200
    reads=[]; offered=[]
    original=github_tools.execute
    async def execute_recorded(args,project,repos):
        reads.append((args['operation'],project,list(repos)))
        return await original(args,project,repos)
    async def model(ollama,req,messages,**kwargs):
        if kwargs.get('format_schema'):
            yield {'type':'model_result','text':'{"memories":[]}','tool_calls':[],'metrics':{},'done_reason':'stop'}
            return
        names=[t['function']['name'] for t in kwargs.get('tools') or []]
        if not any(m['role']=='tool' for m in messages):
            offered.append(names)
            if 'github_read' in names and req.content!='What is the weather?':
                yield {'type':'model_result','text':'','tool_calls':[{'function':{'name':'github_read','arguments':{'operation':'repositories'}}}],'metrics':{},'done_reason':'stop'}
                return
        text='Verified [G1].' if any(m['role']=='tool' for m in messages) else 'Ordinary answer.'
        yield {'type':'delta','content':text}
        yield {'type':'model_result','text':text,'tool_calls':[],'metrics':{},'done_reason':'stop'}
    monkeypatch.setattr(github_tools,'execute',execute_recorded)
    monkeypatch.setattr(model_backend,'stream_turn',model)
    payload={'model':'test','tool_mode':'auto','context':8192}
    def turn(content,cid=None):
        data={**payload,'content':content}
        if cid:data['conversation_id']=cid
        response=client.post('/api/chat',json=data)
        assert response.status_code==200,response.text
        out=[json.loads(x) for x in response.text.splitlines()]
        assert out[-1]['type']=='done',out
        cid=out[-1]['conversation_id']
        saved=client.get('/api/conversations/'+cid).json()['messages'][-1]
        return cid,saved
    cid,first=turn('Can you pull my GitHub repos?')
    assert first['evidence']['sources'][0]['kind']=='github'
    cid,second=turn('How did you get them?',cid)
    cid,third=turn('Are those real?',cid)
    for saved in (second,third):
        assert saved['evidence']['controller']['status']=='verified'
        assert saved['evidence']['github_continuity']['fresh_read_required']
        assert saved['evidence']['github_continuity']['prior_receipt']['operation']=='repositories'
        assert saved['evidence']['sources'][0]['kind']=='github'
    assert len(reads)==3 and all(r==('repositories','personal',['owner/repo']) for r in reads)
    # Cross-project history may not grant access.
    other=client.post('/api/projects',json={'name':'Other'}).json()['id']
    assert client.post('/api/chat',json={**payload,'content':'Are those real?','conversation_id':cid,'project_id':other}).status_code in (403,404)
    # A revoked project grant must not silently fall back to an ungrounded answer.
    assert client.patch('/api/projects/personal',json={'settings':{'plugins':[]}}).status_code==200
    assert client.post('/api/chat',json={**payload,'content':'Are those real?','conversation_id':cid}).status_code==403
    assert client.patch('/api/projects/personal',json={'settings':{'plugins':['github']}}).status_code==200
    monkeypatch.setenv('CREW_GITHUB_PROJECT_REPOS','{}')
    assert client.post('/api/chat',json={**payload,'content':'Are those real?','conversation_id':cid}).status_code==409
    assert len(reads)==3
    monkeypatch.setenv('CREW_GITHUB_PROJECT_REPOS',json.dumps({'personal':['owner/repo']}))
    cid,ordinary=turn('What is the weather?',cid)
    assert offered[-1]==['github_read'] and len(reads)==3
    assert ordinary['evidence']['semantic_routing']['selected']==[]
    assert ordinary['content']=='Ordinary answer.' and not ordinary['evidence']['sources']


def test_github_followup_withholds_unverified_draft(research_client,configured,monkeypatch):
    import app as a
    client,_=research_client
    monkeypatch.setattr(a,'lock',asyncio.Lock())
    assert client.patch('/api/projects/personal',json={'settings':{'plugins':['github'],'memory_mode':'explicit'}}).status_code==200
    async def model(ollama,req,messages,**kwargs):
        if kwargs.get('format_schema'):
            yield {'type':'model_result','text':'{"memories":[]}','tool_calls':[],'metrics':{},'done_reason':'stop'}
            return
        if req.content.startswith('List') and not any(m['role']=='tool' for m in messages):
            yield {'type':'model_result','text':'','tool_calls':[{'function':{'name':'github_read','arguments':{'operation':'repositories'}}}],'metrics':{},'done_reason':'stop'}
            return
        text='Verified [G1].' if req.content.startswith('List') else 'I made up those names.'
        yield {'type':'delta','content':text}
        yield {'type':'model_result','text':text,'tool_calls':[],'metrics':{},'done_reason':'stop'}
    monkeypatch.setattr(model_backend,'stream_turn',model)
    payload={'model':'test','tool_mode':'auto','context':8192}
    first=client.post('/api/chat',json={**payload,'content':'List my GitHub repositories'})
    cid=[json.loads(x) for x in first.text.splitlines()][-1]['conversation_id']
    follow=client.post('/api/chat',json={**payload,'content':'How did you get them?','conversation_id':cid})
    events=[json.loads(x) for x in follow.text.splitlines()]
    assert events[-1]['type']=='done'
    answer=''.join(e['content'] for e in events if e['type']=='delta')
    assert 'Unable to verify' in answer and 'made up' not in answer
    assert events[-1]['metrics']['done_reason']=='unverified_execution'


def test_required_github_evidence_recovers_after_two_native_declines(research_client,configured,monkeypatch):
    """Reproduce real Qwen staging: two declines, then one constrained read."""
    import app as a
    import agent_control
    client,_=research_client
    monkeypatch.setattr(a,'lock',asyncio.Lock())
    monkeypatch.setenv('CREW_GITHUB_PROJECT_REPOS',json.dumps({'personal':['owner/crew-ai']}))
    assert client.patch('/api/projects/personal',json={'settings':{'plugins':['github'],'memory_mode':'off'}}).status_code==200
    actions=[];native=[];structured=[]
    original=github_tools.execute
    async def execute_recorded(args,project,repos):
        actions.append(dict(args))
        return await original(args,project,repos)
    async def request(endpoint,params,token):
        assert endpoint=='/repos/owner/crew-ai/contents/' and token==TOKEN
        return [{'name':'README.md','path':'README.md','type':'file','sha':'b'*40}]
    async def model(ollama,req,messages,**kw):
        schema=kw.get('format_schema')
        names=[s['function']['name'] for s in kw.get('tools') or []]
        if schema:
            assert schema==agent_control.github_recovery_schema(['owner/crew-ai'])
            assert req.content=='Can you connect to github?'
            structured.append(req.content)
            text=json.dumps(dict(operation='repositories',repository='',path='',ref=''))
        else:
            native.append((req.content,names))
            received=any(m['role']=='tool' for m in messages)
            if req.content=="What's in crew-ai?" and not received:
                assert any(m['role']=='system' and 'owner/crew-ai' in m['content'] for m in messages)
                yield {'type':'model_result','text':'','tool_calls':[{'function':{'name':'github_read','arguments':{'operation':'directory','repository':'owner/crew-ai'}}}],'metrics':{},'done_reason':'tool_calls'}
                return
            text='Verified [G1].' if received else 'Good morning!' if req.content=='Good morning' else 'I cannot access GitHub.'
            yield {'type':'delta','content':text}
        yield {'type':'model_result','text':text,'tool_calls':[],'metrics':{},'done_reason':'stop'}
    monkeypatch.setattr(github_tools,'execute',execute_recorded)
    monkeypatch.setattr(github_tools,'request',request)
    monkeypatch.setattr(model_backend,'stream_turn',model)
    body={'model':'test','tool_mode':'auto','context':8192}
    def turn(text,cid=None):
        response=client.post('/api/chat',json={**body,'content':text,**({'conversation_id':cid} if cid else {})})
        events=[json.loads(line) for line in response.text.splitlines()]
        assert events[-1]['type']=='done',events
        cid=events[-1]['conversation_id']
        msg=client.get('/api/conversations/'+cid).json()['messages'][-1]
        return cid,msg,events
    cid,first,events=turn('Can you connect to github?')
    assert first['evidence']['controller']['status']=='verified'
    assert first['evidence']['github_recovery']['status']=='verified'
    assert first['evidence']['github_recovery']['operation']=='repositories'
    assert actions==[{'operation':'repositories'}]
    assert structured==['Can you connect to github?']
    assert len(native)==3
    assert all(names==['github_read'] for _,names in native)
    assert 'I cannot access GitHub' not in ''.join(e.get('content','') for e in events if e['type']=='delta')
    assert first['evidence']['sources'][0]['locator']=='repositories'
    assert json.loads(first['evidence']['sources'][0]['text'])['result']['repositories']==['owner/crew-ai']
    cid,second,_=turn("What's in crew-ai?",cid)
    assert second['evidence']['semantic_routing']['selected']==['github_read']
    assert second['evidence']['working_memory']['records'][0]['repositories']==['owner/crew-ai']
    assert second['evidence']['sources'][0]['locator']=='directory'
    assert 'github_recovery' not in second['evidence']
    cid,third,_=turn('Good morning',cid)
    assert third['content']=='Good morning!'
    assert third['evidence']['semantic_routing']['selected']==[]
    assert 'github_recovery' not in third['evidence']
    assert actions==[{'operation':'repositories'},{'operation':'directory','repository':'owner/crew-ai'}]
    assert structured==['Can you connect to github?']


@pytest.mark.parametrize('mode',['unauthorized','malformed','failed_read','revoked'])
def test_required_github_recovery_fails_closed(research_client,configured,monkeypatch,mode):
    import app as a
    client,_=research_client
    monkeypatch.setattr(a,'lock',asyncio.Lock())
    assert client.patch('/api/projects/personal',json={'settings':{'plugins':['github'],'memory_mode':'off'}}).status_code==200
    calls=[];selections=[]
    original=github_tools.execute
    async def execute_recorded(args,project,repos):
        calls.append(args)
        if mode=='failed_read':return {'error':'GitHub connection unavailable.'}
        return await original(args,project,repos)
    async def model(ollama,req,messages,**kw):
        if kw.get('format_schema'):
            selections.append(1)
            data=dict(operation='repositories',repository='',path='',ref='')
            if mode=='unauthorized':data.update(operation='file',repository='owner/other',path='README.md')
            if mode=='malformed':data={'operation':'repositories','url':'https://example.org'}
            if mode=='revoked':monkeypatch.setenv('CREW_GITHUB_PROJECT_REPOS','{}')
            text=json.dumps(data)
        else:
            text='Unverified claim.'
            yield {'type':'delta','content':text}
        yield {'type':'model_result','text':text,'tool_calls':[],'metrics':{},'done_reason':'stop'}
    monkeypatch.setattr(github_tools,'execute',execute_recorded)
    monkeypatch.setattr(model_backend,'stream_turn',model)
    response=client.post('/api/chat',json={'model':'test','content':'Can you connect to github?','tool_mode':'auto','context':8192})
    events=[json.loads(line) for line in response.text.splitlines()]
    assert events[-1]['type']=='done',events
    assert events[-1]['metrics']['done_reason']=='unverified_execution'
    answer=''.join(e.get('content','') for e in events if e['type']=='delta')
    assert 'Unable to verify' in answer and 'Unverified claim' not in answer
    assert len(selections)==1
    saved=client.get('/api/conversations/'+events[-1]['conversation_id']).json()['messages'][-1]
    if mode in ('unauthorized','malformed'):
        assert calls==[] and saved['evidence']['github_recovery']['status']=='unavailable'
    else:
        assert calls==[{'operation':'repositories'}] and saved['evidence']['github_recovery']['status']=='failed'
    assert saved['evidence']['controller']['status']=='incomplete'


def test_recovery_policy_requires_new_explicit_unattempted_grant():
    import agent_control as control
    plan={'github_recovery':control.GITHUB_RECOVERY_VERSION,'routing':{'github':True},'github_repos':['owner/repo']}
    budget={'used':{'github':0},'model_limit':10}
    state={'replans':1,'generation':2,'evidence':{}}
    def eligible(p=plan,b=budget,s=state,missing=['github_read'],available=['github_read']):
        return control.github_recovery_eligible(p,missing,b,s,available)
    assert eligible()
    assert not eligible(p={**plan,'github_recovery':None})
    assert not eligible(p={**plan,'routing':{'github':False}})
    assert not eligible(p={**plan,'github_repos':[]})
    assert not eligible(b={**budget,'used':{'github':1}})
    assert not eligible(s={**state,'replans':0})
    assert not eligible(s={**state,'generation':9})
    assert not eligible(s={**state,'tool_budget_exhausted':True})
    assert not eligible(s={**state,'evidence':{'github_recovery':{'status':'failed'}}})
    assert not eligible(missing=[])
    assert not eligible(available=[])
