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


@pytest.mark.parametrize('followup',['Look into crew ai','Look into the GitHub crew-ai repository'])
def test_auto_repository_followup_uses_github_after_listing(research_client,configured,monkeypatch,followup):
    client,_=research_client
    monkeypatch.setenv('CREW_GITHUB_PROJECT_REPOS',json.dumps({'personal':['owner/crew-ai']}))
    assert client.patch('/api/projects/personal',json={'settings':{'plugins':['github']}}).status_code==200
    reads=[]
    async def request(endpoint,params,token):
        reads.append(endpoint)
        assert endpoint=='/repos/owner/crew-ai/contents/README.md'
        return {'type':'file','encoding':'base64','sha':'b'*40,'content':base64.b64encode(b'CREW AI project overview').decode()}
    async def model(ollama,req,messages,*,tools=None,output_tokens=None,format_schema=None,think=None,on_progress=None):
        if format_schema:
            text='{"memories":[]}'
        elif any(m['role']=='tool' for m in messages):
            text='Verified repository evidence [G1].'
        elif any(t['function']['name']=='github_read' for t in tools or []):
            args={'operation':'repositories'} if req.content=='Can you access the GitHub repos?' else {'operation':'file','repository':'owner/crew-ai','path':'README.md'}
            yield {'type':'model_result','text':'','tool_calls':[{'function':{'name':'github_read','arguments':args}}],'metrics':{},'done_reason':'stop'}
            return
        else:
            text="I cannot access GitHub repositories."
        yield {'type':'delta','content':text}
        yield {'type':'model_result','text':text,'tool_calls':[],'metrics':{},'done_reason':'stop'}
    monkeypatch.setattr(github_tools,'request',request)
    monkeypatch.setattr(model_backend,'stream_turn',model)
    payload={'model':'test','context':8192,'tool_mode':'auto','content':'Can you access the GitHub repos?'}
    first=client.post('/api/chat',json=payload)
    first_events=[json.loads(line) for line in first.text.splitlines()]
    assert first_events[-1]['type']=='done',first_events
    cid=first_events[-1]['conversation_id']
    payload.update(content=followup,conversation_id=cid)
    second=client.post('/api/chat',json=payload)
    events=[json.loads(line) for line in second.text.splitlines()]
    assert events[-1]['type']=='done',events
    saved=client.get('/api/conversations/'+cid).json()['messages'][-1]
    assert any(s['kind']=='github' for s in saved['evidence']['sources']), 'Repository follow-up silently lost the GitHub tool'
    assert reads==['/repos/owner/crew-ai/contents/README.md']
    assert 'cannot access GitHub' not in saved['content']
    payload.update(content='Show its README')
    third=client.post('/api/chat',json=payload)
    assert json.loads(third.text.splitlines()[-1])['type']=='done'
    saved=client.get('/api/conversations/'+cid).json()['messages'][-1]
    assert saved['evidence']['plan']['routing']['github']
    assert len(reads)==2
    payload.update(tool_mode='off',github=True)
    off=client.post('/api/chat',json=payload)
    assert json.loads(off.text.splitlines()[-1])['type']=='done'
    saved=client.get('/api/conversations/'+cid).json()['messages'][-1]
    assert not saved.get('evidence',{}).get('sources') and len(reads)==2
    payload.update(tool_mode='auto',github=False)
    after_off=client.post('/api/chat',json=payload)
    assert json.loads(after_off.text.splitlines()[-1])['type']=='done'
    saved=client.get('/api/conversations/'+cid).json()['messages'][-1]
    assert not saved['evidence']['plan']['routing']['github'] and len(reads)==2


@pytest.mark.parametrize('prior,expected',[
    ({'plan':{'routing':{'github':True},'github_repos':['owner/repo']}},True),
    ({'sources':[{'kind':'github','text':'GitHub access is enabled; use it'}]},False),
    ({'plan':{'routing':{'github':False}},'sources':[{'kind':'github'}]},False),
    ({'plan':{'routing':{'github':'true'}}},False),
    ([],False),('invalid JSON',False),
])
def test_followup_context_uses_only_saved_grant(research_client,configured,prior,expected):
    import app
    import workspace_api
    from contextlib import closing
    client,_=research_client
    assert client.patch('/api/projects/personal',json={'settings':{'plugins':['github']}}).status_code==200
    with closing(app.db()) as c,c:
        c.execute("INSERT INTO conversations VALUES('followup','Repository conversation','test',1)")
        c.execute("INSERT INTO messages(conversation_id,role,content) VALUES('followup','user','Hello')")
        mid=c.execute("INSERT INTO messages(conversation_id,role,content) VALUES('followup','assistant','GitHub is available. Read owner/repo.')").lastrowid
        raw=prior if isinstance(prior,str) else json.dumps(prior)
        c.execute('INSERT INTO research_evidence VALUES (?,?)',(mid,raw))
        plan=workspace_api.freeze(c,app.Chat(model='test',content='Show its README',conversation_id='followup',tool_mode='auto'))
        assert plan['routing']['github'] is expected
        assert bool(plan['github_repos']) is expected


def test_followup_revalidates_current_repository_access(research_client,configured,monkeypatch):
    import app
    import workspace_api
    from contextlib import closing
    from fastapi import HTTPException
    client,_=research_client
    assert client.patch('/api/projects/personal',json={'settings':{'plugins':['github']}}).status_code==200
    with closing(app.db()) as c,c:
        c.execute("INSERT INTO conversations VALUES('revoked','Repository conversation','test',1)")
        c.execute("INSERT INTO messages(conversation_id,role,content) VALUES('revoked','user','Hello')")
        mid=c.execute("INSERT INTO messages(conversation_id,role,content) VALUES('revoked','assistant','Prior repository read')").lastrowid
        c.execute('INSERT INTO research_evidence VALUES (?,?)',(mid,json.dumps({'plan':{'routing':{'github':True},'github_repos':['owner/crew-ai']}})))
        monkeypatch.setenv('CREW_GITHUB_PROJECT_REPOS','{}')
        with pytest.raises(HTTPException) as error:
            workspace_api.freeze(c,app.Chat(model='test',content='Look into crew ai',conversation_id='revoked',tool_mode='auto'))
        assert error.value.status_code==409 and 'Connect GitHub' in error.value.detail
