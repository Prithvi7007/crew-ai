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
    assert execute({'operation':'repositories'})=={'repositories':['owner/repo']}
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
