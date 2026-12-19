"""Native MCP availability across idle time, restarts, and model tool calls."""
import asyncio
from contextlib import closing
import json

import pytest

import app as a
import github_tools
import mcp_registry as registry
import mcp_transport
import model_backend
import workspace_api
from test_research_api import research_client
from test_mcp import configured, REMOTE, SCHEMA, TOKEN


@pytest.fixture
def native(configured, research_client, monkeypatch):
    client,_=research_client
    calls=[]
    control={'drift':False,'offline':False}
    async def rpc(endpoint,token,method,params):
        assert token==TOKEN
        calls.append(method)
        if method=='tools/list':
            if control['offline']:raise mcp_transport.McpTransportError('private '+TOKEN)
            remote={**REMOTE,'inputSchema':{**SCHEMA,'required':[]}} if control['drift'] else REMOTE
            return {'tools':[remote]}
        assert method=='tools/call' and params=={'name':'stock','arguments':{'sku':'A'}}
        return {'content':[{'type':'text','text':'Stock: 7'}]}
    monkeypatch.setattr(mcp_transport,'rpc',rpc)
    tool,=client.post('/api/mcp/servers/warehouse/discover').json()
    assert client.patch('/api/projects/personal',json={'settings':{'plugins':[tool['key'],'github'],'memory_mode':'off'}}).status_code==200
    monkeypatch.setattr(github_tools,'configured',lambda pid:True)
    monkeypatch.setattr(github_tools,'allowed',lambda pid:['owner/repo'])
    return client,tool,calls,control


def expire(tool):
    expires,descriptors,server=registry._CACHE[tool['server_id']]
    registry._CACHE[tool['server_id']]=(0,descriptors,server)


def chat(client,content='Call the MCP stock tool directly for SKU A',**kw):
    return client.post('/api/chat',json={'model':'test','content':content,'tool_mode':'auto','context':8192,**kw})


@pytest.mark.parametrize('cache',['expired','restart','expires_during_inference'])
def test_native_tool_remains_callable(native,monkeypatch,cache):
    client,tool,calls,_=native
    name=registry.alias(tool)
    if cache=='expired':expire(tool)
    elif cache=='restart':registry._CACHE.clear()
    async def stream(ollama,req,messages,**kwargs):
        names=[s['function']['name'] for s in kwargs.get('tools') or []]
        if any(m.get('role')=='tool' for m in messages):
            yield {'type':'delta','content':'Stock: 7 [M1].'}
            yield {'type':'model_result','text':'Stock: 7 [M1].','tool_calls':[],'metrics':{},'done_reason':'stop'}
            return
        assert name in names and 'github_read' in names
        system=' '.join(m['content'] for m in messages if m['role']=='system')
        assert 'You are CREW AI' in system and name+' = warehouse: stock' in system
        assert 'not Python code' in system
        assert 'actually use github_read;' not in system
        if cache=='expires_during_inference':expire(tool)
        yield {'type':'model_result','text':'','tool_calls':[{'function':{'name':name,'arguments':{'sku':'A'}}}],'metrics':{},'done_reason':'stop'}
    monkeypatch.setattr(model_backend,'stream_turn',stream)
    r=chat(client)
    assert r.status_code==200,r.text
    ev=[json.loads(line) for line in r.text.splitlines()]
    assert ev[-1]['type']=='done',ev
    assert calls==['tools/list','tools/list','tools/list','tools/call']
    evidence=client.get('/api/conversations/'+ev[-1]['conversation_id']).json()['messages'][-1]['evidence']
    assert evidence['runtime_receipts']==[{'tool':name,'status':'verified','source_labels':['M1']}]
    assert evidence['mcp_availability']['state']=='ready'
    assert TOKEN not in r.text


@pytest.mark.parametrize('failure',['drift','offline'])
def test_unavailable_mcp_is_visible_not_forced_github(native,monkeypatch,failure):
    client,tool,calls,control=native
    expire(tool);control[failure]=True
    async def stream(ollama,req,messages,**kwargs):
        assert registry.alias(tool) not in [s['function']['name'] for s in kwargs.get('tools') or []]
        system=' '.join(m['content'] for m in messages if m['role']=='system')
        assert 'No native MCP functions are offered' in system
        assert 'not_configured' not in system
        text='The requested MCP function is unavailable.'
        yield {'type':'delta','content':text}
        yield {'type':'model_result','text':text,'tool_calls':[],'metrics':{},'done_reason':'stop'}
    monkeypatch.setattr(model_backend,'stream_turn',stream)
    r=chat(client)
    assert r.status_code==200,r.text
    ev=[json.loads(line) for line in r.text.splitlines()]
    assert ev[-1]['type']=='done',ev
    evidence=client.get('/api/conversations/'+ev[-1]['conversation_id']).json()['messages'][-1]['evidence']
    assert evidence['mcp_availability']['state']=='unavailable'
    assert any('No native MCP functions' in w for w in evidence['warnings'])
    assert not any(r['status']=='verified' for r in evidence.get('runtime_receipts',[]))
    assert 'tools/call' not in calls and TOKEN not in r.text


def test_capabilities_refresh_only_existing_grant(native):
    client,tool,calls,_=native
    registry._CACHE.clear()
    other=client.post('/api/projects',json={'name':'Unapproved'}).json()['id']
    result=client.get('/api/capabilities',params={'project_id':other}).json()['mcp']
    assert result=={'granted':0,'configured':1,'connected':1,'available':0,'state':'not_granted'}
    assert calls==['tools/list'] and registry.snapshot()==[]
    assert client.get('/api/capabilities').json()['mcp']['state']=='ready'
    assert calls==['tools/list','tools/list']
    assert client.get('/api/capabilities').json()['mcp']['available']==1
    assert calls==['tools/list','tools/list']
    assert client.patch('/api/projects/personal',json={'settings':{'plugins':['github']}}).status_code==200
    registry._CACHE.clear()
    assert client.get('/api/capabilities').json()['mcp']['state']=='not_granted'
    assert calls==['tools/list','tools/list']


def test_explicit_negative_and_manual_no_refresh(native):
    client,tool,calls,_=native
    registry._CACHE.clear()
    async def validate():
        await workspace_api.refresh_mcp(a.db,a.Chat(model='test',content='Do not use MCP tools',tool_mode='auto'))
        await workspace_api.refresh_mcp(a.db,a.Chat(model='test',content='Call MCP',tool_mode='manual'))
        await workspace_api.refresh_mcp(a.db,a.Chat(model='test',content='Call MCP',tool_mode='off'))
    asyncio.run(validate())
    assert calls==['tools/list'] and registry.snapshot()==[]


def test_revocation_during_refresh_denies_dispatch(native,monkeypatch):
    client,tool,calls,_=native
    registry._CACHE.clear()
    original=mcp_transport.rpc
    async def rpc(*args):
        result=await original(*args)
        with closing(a.db()) as c,c:
            settings=json.loads(c.execute("SELECT settings FROM projects WHERE id='personal'").fetchone()[0])
            settings['plugins']=['github']
            c.execute("UPDATE projects SET settings=? WHERE id='personal'",(json.dumps(settings),))
        return result
    monkeypatch.setattr(mcp_transport,'rpc',rpc)
    async def validate():
        req=a.Chat(model='test',content='Call MCP stock tool',tool_mode='auto')
        await workspace_api.refresh_mcp(a.db,req)
        with closing(a.db()) as db:return workspace_api.freeze(db,req)
    plan=asyncio.run(validate())
    assert plan['mcp_tools']==[] and plan['routing']['mcp_availability']['state']=='not_granted'
    assert calls==['tools/list','tools/list']


def test_model_refusal_is_replanned_and_unverified_draft_withheld(native,monkeypatch):
    client,tool,calls,_=native
    attempts=[]
    async def stream(ollama,req,messages,**kwargs):
        attempts.append(messages)
        text='I am a separate assistant and the MCP bridge is not connected to me.'
        yield {'type':'delta','content':text}
        yield {'type':'model_result','text':text,'tool_calls':[],'metrics':{},'done_reason':'stop'}
    monkeypatch.setattr(model_backend,'stream_turn',stream)
    r=chat(client)
    ev=[json.loads(line) for line in r.text.splitlines()]
    assert ev[-1]['type']=='done',ev
    assert len(attempts)==2 and 'Execution controller: an explicit MCP invocation' in attempts[-1][-1]['content']
    assert 'separate assistant' not in r.text and 'No successful native MCP tool result' in r.text
    evidence=client.get('/api/conversations/'+ev[-1]['conversation_id']).json()['messages'][-1]['evidence']
    assert evidence['mcp_execution']['status']=='unverified' and calls==['tools/list']


def test_explanation_never_requires_connector_call(native):
    client,tool,calls,_=native
    with closing(a.db()) as db:
        plan=workspace_api.freeze(db,a.Chat(model='test',content='How do I call an MCP tool?',tool_mode='auto'))
    assert not plan['routing']['mcp_execution_requested']
    assert calls==['tools/list']


def test_plugins_panel_recovers_expired_grants(native):
    client,tool,calls,_=native
    expire(tool)
    catalog=client.get('/api/plugins').json()
    assert any(t.get('key')==tool['key'] for t in catalog)
    assert calls==['tools/list','tools/list']
    assert registry.snapshot()==[tool]
