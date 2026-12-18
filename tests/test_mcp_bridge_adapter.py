import asyncio
import json

import httpx
import pytest
from starlette.testclient import TestClient

import mcp_bridge_adapter as bridge
import mcp_registry as registry
import mcp_transport as transport
from test_research_api import research_client

REAL_CLIENT=httpx.AsyncClient

INGRESS='test-bridge-ingress-credential'
CONFIG={'id':'development-bridge','port':18092,'token_env':'CREW_MCP_BRIDGE_TOKEN',
        'repository':'crew-dev-bridge','tools':['crew_repo_status','crew_read_file','crew_diff','crew_check_status'],
        'reviewed_bridge_revision':'26cacb229313053c116643fc74adb7092791c481','policy_epoch':'d'*32}

def fixture_tool(name):
    props={'repository':{'default':'crew_games','title':'Repository','type':'string'}}
    required=[]
    if name=='crew_read_file':
        props['path']={'title':'Path','type':'string'};required=['path']
    if name=='crew_check_status':
        props['job_id']={'title':'Job Id','type':'string'};required=['job_id']
    return {'name':name,'description':'Untrusted upstream description',
            'inputSchema':{'properties':props,'title':name+'Arguments','type':'object',**({'required':required} if required else {})}}

@pytest.fixture
def config(monkeypatch):
    monkeypatch.setenv('CREW_MCP_BRIDGE_TOKEN',INGRESS)
    return bridge.parse_config(json.dumps(CONFIG))

def mock_bridge(monkeypatch,mode='success',adapter_app=None):
    original=REAL_CLIENT
    calls=[]
    def handler(request):
        assert str(request.url)=='http://127.0.0.1:8777/mcp'
        assert 'authorization' not in request.headers and INGRESS not in request.content.decode()
        data=json.loads(request.content);m=data['method'];calls.append(data)
        if mode=='redirect':return httpx.Response(307,headers={'Location':'http://evil.example/mcp'})
        if m=='initialize':
            assert 'mcp-protocol-version' not in request.headers
            result={'protocolVersion':'2025-03-26','serverInfo':{'name':'CREW Development Bridge','version':'1.0.0'},'capabilities':{'tools':{}}}
            if mode=='version':result['protocolVersion']='2019-01-01'
            if mode=='identity':result['serverInfo']['name']='Other server'
            if mode=='session':return httpx.Response(200,headers={'Mcp-Session-Id':'unexpected'},json={'jsonrpc':'2.0','id':data['id'],'result':result})
        elif m=='notifications/initialized':
            assert 'id' not in data and request.headers['mcp-protocol-version']=='2025-03-26'
            return httpx.Response(202)
        elif m=='tools/list':
            assert request.headers['mcp-protocol-version']=='2025-03-26'
            tools=[fixture_tool(name) for name in CONFIG['tools']]+[fixture_tool('crew_create_branch'),fixture_tool('crew_vps_execute')]
            if mode=='drift':tools[0]['inputSchema']['properties']['extra']={'type':'string'}
            if mode=='write_hint':tools[0]['annotations']={'readOnlyHint':False}
            result={'tools':tools}
        elif m=='tools/call':
            assert data['params']['arguments']['repository']=='crew-dev-bridge'
            result={'content':[{'type':'text','text':'{"branch":"feature/test","production_access":false}'}]}
            if mode=='input_required':result['resultType']='input_required'
            if mode=='tool_error':result={'isError':True,'content':[{'type':'text','text':'private upstream error'}]}
        else:raise AssertionError(m)
        return httpx.Response(200,json={'jsonrpc':'2.0','id':data['id'],'result':result})
    class Routed(httpx.AsyncBaseTransport):
        async def handle_async_request(self,request):
            if request.url.port==18092:
                return await httpx.ASGITransport(app=adapter_app).handle_async_request(request)
            if request.url.port==8777:return handler(request)
            if request.url.path=='/api/tags':return httpx.Response(200,json={'models':[{'name':'test'}]})
            raise AssertionError('Unexpected fixture route')
    def client(**kwargs):
        if adapter_app is not None:return original(transport=Routed(),**kwargs)
        assert kwargs['trust_env'] is False and kwargs['follow_redirects'] is False
        return original(transport=httpx.MockTransport(handler),**kwargs)
    monkeypatch.setattr(bridge.httpx,'AsyncClient',client)
    return calls

def api(client,config,method='tools/list',params=None,token=INGRESS,**headers):
    params=params or {}
    h={'Authorization':'Bearer '+token,'Mcp-Protocol-Version':transport.PROTOCOL,
        'Mcp-Method':method,'X-Crew-Mcp-Relay-Policy':config.policy}
    if method=='tools/call':h['Mcp-Name']=params.get('name','')
    return client.post('/mcp',headers={**h,**headers},json={'jsonrpc':'2.0','id':'b'*32,'method':method,'params':{
        **params,'_meta':{'io.modelcontextprotocol/protocolVersion':transport.PROTOCOL}}})

def test_discovery_and_scoped_execution(config,monkeypatch):
    calls=mock_bridge(monkeypatch)
    with TestClient(bridge.create_app(config),base_url='http://127.0.0.1:18092') as client:
        assert api(client,config,token='wrong').status_code==401
        assert api(client,config,method='tools/call',params={'name':'crew_create_branch','arguments':{}}).status_code==400
        assert api(client,config,method='tools/call',params={'name':'crew_repo_status','arguments':{'repository':'wedding'}}).status_code==400
        assert calls==[]
        tools=api(client,config).json()['result']['tools']
        assert {t['name'] for t in tools}==set(CONFIG['tools'])
        assert all(t['annotations']['readOnlyHint'] is True and t['inputSchema']['additionalProperties'] is False for t in tools)
        assert all('repository' not in t['inputSchema']['properties'] for t in tools)
        assert all('Untrusted upstream' not in t['description'] for t in tools)
        r=api(client,config,method='tools/call',params={'name':'crew_repo_status','arguments':{}})
        assert r.status_code==200
        assert 'feature/test' in r.text
        assert [c['method'] for c in calls]==['initialize','notifications/initialized','tools/list']*2+['tools/call']
        assert calls[-1]['params']=={'name':'crew_repo_status','arguments':{'repository':'crew-dev-bridge'}}

@pytest.mark.parametrize('mode',['redirect','version','identity','session','drift','write_hint'])
def test_unsafe_upstream_denied(config,monkeypatch,mode):
    calls=mock_bridge(monkeypatch,mode)
    with TestClient(bridge.create_app(config),base_url='http://127.0.0.1:18092') as client:
        r=api(client,config,method='tools/call',params={'name':'crew_repo_status','arguments':{}})
        assert r.status_code==502 and INGRESS not in r.text
        assert not any(c['method']=='tools/call' for c in calls)

@pytest.mark.parametrize('path',['../secret','/etc/passwd','.env','.env.dev','secrets/key.txt','foo/../bar','a\\b','private.pem','a//b'])
def test_protected_source_path(config,monkeypatch,path):
    calls=mock_bridge(monkeypatch)
    with TestClient(bridge.create_app(config),base_url='http://127.0.0.1:18092') as client:
        r=api(client,config,method='tools/call',params={'name':'crew_read_file','arguments':{'path':path}})
        assert r.status_code==400 and not calls

@pytest.mark.parametrize('change',[{'port':8777},{'repository':'crew-ai'},{'tools':['crew_vps_execute']},{'tools':['crew_repo_status','crew_repo_status']},{'reviewed_bridge_revision':'main'},{'policy_epoch':'bad'},{'upstream_url':'https://evil.example'}])
def test_config_rejects_unsupported_policy(config,change):
    with pytest.raises(bridge.BridgeConfigError):bridge.parse_config(json.dumps({**CONFIG,**change}))

def test_catalog_binding(config,monkeypatch):
    catalog=bridge.catalog(config)
    assert INGRESS not in json.dumps(catalog)
    first=registry.parse_config(json.dumps(catalog))['development-bridge']
    second=registry.parse_config(json.dumps(bridge.catalog(bridge.parse_config(json.dumps({**CONFIG,'repository':'crew_games'})))))['development-bridge']
    assert registry.catalog_hash(first)!=registry.catalog_hash(second)
    assert not {t['key'] for t in first.tools}&{t['key'] for t in second.tools}


def test_managed_bridge_model_dispatch_receipt_and_disconnect(config,research_client,monkeypatch):
    import app as a
    import model_backend
    client,_=research_client
    monkeypatch.setenv('CREW_AI_DB',str(a.DB))
    monkeypatch.setenv('CREW_MCP_MANAGER_CATALOG_JSON',json.dumps(bridge.catalog(config)))
    monkeypatch.delenv('CREW_MCP_REGISTRY_JSON',raising=False)
    monkeypatch.setattr(registry,'_CACHE',{})
    monkeypatch.setattr(registry,'_MANAGER_LOCK',asyncio.Lock())
    monkeypatch.setattr(a,'lock',asyncio.Lock())
    calls=mock_bridge(monkeypatch,adapter_app=bridge.create_app(config))
    connected=client.post('/api/mcp/connections/development-bridge/connect',json={'token':INGRESS})
    assert connected.status_code==200,connected.text
    assert INGRESS not in connected.text
    tool=next(t for t in connected.json()['tools'] if t['tool_name']=='crew_repo_status')
    name=registry.alias(tool)
    assert client.patch('/api/projects/personal',json={'settings':{'plugins':[tool['key']]}}).status_code==200
    async def stream(ollama,req,messages,**kwargs):
        if any(t['function']['name']==name for t in kwargs.get('tools') or []) and not any(m.get('tool_name')==name for m in messages):
            yield {'type':'model_result','text':'','tool_calls':[{'function':{'name':name,'arguments':{}}}],'metrics':{},'done_reason':'stop'}
        else:
            yield {'type':'delta','content':'Checkout: feature/test [M1].'}
            yield {'type':'model_result','text':'Checkout: feature/test [M1].','tool_calls':[],'metrics':{},'done_reason':'stop'}
    monkeypatch.setattr(model_backend,'stream_turn',stream)
    # Repository vocabulary must not force GitHub or block a granted MCP.
    response=client.post('/api/chat',json={'model':'test','content':'Use the enabled read-only Development Bridge repository status tool now, with no arguments. Retrieve the current branch and exact HEAD commit of the scoped development checkout.','tool_mode':'auto','context':8192})
    assert INGRESS not in response.text
    events=[json.loads(x) for x in response.text.splitlines()]
    assert events[-1]['type']=='done',events
    evidence=client.get('/api/conversations/'+events[-1]['conversation_id']).json()['messages'][-1]['evidence']
    assert evidence['runtime_receipts']==[{'tool':name,'status':'verified','source_labels':['M1']}]
    assert INGRESS not in json.dumps(evidence)
    # Explicit GitHub requests still require their own permission. A generic
    # MCP grant cannot authorize GitHub, and a negative MCP request stays blocked.
    assert client.post('/api/chat',json={'model':'test','content':'List my GitHub repositories','tool_mode':'auto','context':8192}).status_code==403
    assert client.post('/api/chat',json={'model':'test','content':'Read the repository status without MCP','tool_mode':'auto','context':8192}).status_code==403
    # With both independently authorized, generic repository requests offer
    # both native capabilities instead of forcing a GitHub evidence contract.
    import github_tools
    import workspace_api
    from contextlib import closing
    monkeypatch.setattr(github_tools,'configured',lambda project_id:True)
    monkeypatch.setattr(github_tools,'allowed',lambda project_id:['owner/repo'])
    assert client.patch('/api/projects/personal',json={'settings':{'plugins':[tool['key'],'github']}}).status_code==200
    with closing(a.db()) as db:
        plan=workspace_api.freeze(db,a.Chat(model='test',content='Retrieve repository status and HEAD commit',tool_mode='auto'))
        assert not plan['routing']['github'] and 'repository_task' not in plan['routing']
        assert {name,'github_read'} <= set(plan['routing']['semantic_candidates'])
        assert plan['github_repos']==['owner/repo']
        explicit=workspace_api.freeze(db,a.Chat(model='test',content='List my GitHub repositories',tool_mode='auto'))
        assert explicit['routing']['github']
    assert client.patch('/api/projects/personal',json={'settings':{'plugins':[tool['key']]}}).status_code==200
    target=asyncio.run(registry.prepare_call(tool,{}))
    assert client.delete('/api/mcp/connections/development-bridge').status_code==200
    with pytest.raises(registry.McpUnavailable):asyncio.run(registry.call(target,tool,{}))
    assert sum(c['method']=='tools/call' for c in calls)==1


def test_read_file_and_error_result_are_scoped(config,monkeypatch):
    calls=mock_bridge(monkeypatch,mode='tool_error')
    with TestClient(bridge.create_app(config),base_url='http://127.0.0.1:18092') as client:
        r=api(client,config,method='tools/call',params={'name':'crew_read_file','arguments':{'path':'bridge/server.py'}})
        assert r.status_code==200 and r.json()['result']['isError'] is True
        assert 'private upstream error' not in r.text
        assert calls[-1]['params']['arguments']=={'path':'bridge/server.py','repository':'crew-dev-bridge'}
        before=len(calls)
        assert api(client,config,method='tools/call',params={'name':'crew_check_status','arguments':{'job_id':'invalid'}}).status_code==400
        assert len(calls)==before

def test_bridge_continuation_is_not_a_verified_read(config,monkeypatch):
    calls=mock_bridge(monkeypatch,mode='input_required')
    with TestClient(bridge.create_app(config),base_url='http://127.0.0.1:18092') as client:
        r=api(client,config,method='tools/call',params={'name':'crew_repo_status','arguments':{}})
        assert r.status_code==502 and 'feature/test' not in r.text
        assert sum(c['method']=='tools/call' for c in calls)==1
