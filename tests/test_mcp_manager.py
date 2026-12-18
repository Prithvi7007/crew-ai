import asyncio
import json
import os
import stat
from contextlib import closing
import pytest
import app as a
import mcp_registry as registry
import mcp_transport
from test_research_api import research_client

TOKEN='secret-manager-credential'
ROTATED='rotated-manager-credential'
SCHEMA={'type':'object','properties':{'sku':{'type':'string'}},'required':['sku'],'additionalProperties':False}
REMOTE={'name':'stock','inputSchema':SCHEMA,'annotations':{'readOnlyHint':True},'description':'unsafe remote description'}
CATALOG={'servers':[{'id':'warehouse','endpoint':'http://127.0.0.1:18091/mcp','token_env':'CREW_MCP_WAREHOUSE_TOKEN','tools':[{'name':'stock','description':'Reviewed stock lookup','input_schema':SCHEMA,'read_only':True}]}]}

@pytest.fixture
def manager(research_client,monkeypatch,tmp_path):
    client,_=research_client
    monkeypatch.setenv('CREW_AI_DB',str(a.DB))
    monkeypatch.setenv('CREW_MCP_MANAGER_CATALOG_JSON',json.dumps(CATALOG))
    monkeypatch.delenv('CREW_MCP_REGISTRY_JSON',raising=False)
    monkeypatch.setattr(registry,'_CACHE',{})
    calls=[]
    async def rpc(endpoint,token,method,params):
        calls.append((endpoint,token,method))
        assert endpoint==CATALOG['servers'][0]['endpoint']
        assert token in (TOKEN,ROTATED)
        return {'tools':[REMOTE,{'name':'unapproved','inputSchema':SCHEMA,'annotations':{'readOnlyHint':True}}]}
    monkeypatch.setattr(mcp_transport,'rpc',rpc)
    return client,calls

def test_connect_review_rotate_disconnect(manager):
    client,calls=manager
    r=client.get('/api/mcp/connections')
    assert r.status_code==200
    assert r.json()==[{'id':'warehouse','approved_tools':1,'connected':False,'needs_reconnect':False}]
    assert client.get('/api/mcp/servers').json()==[]
    assert client.post('/api/mcp/connections/unknown/connect',json={'token':TOKEN}).status_code==404
    assert not calls
    assert client.post('/api/mcp/connections/warehouse/connect',json={'token':TOKEN,'endpoint':'http://127.0.0.1:8091/mcp'}).status_code==422
    assert not calls
    r=client.post('/api/mcp/connections/warehouse/connect',json={'token':TOKEN})
    assert r.status_code==200,r.text
    assert TOKEN not in r.text and ROTATED not in r.text
    tool,=r.json()['tools']
    assert tool['description']=='Reviewed stock lookup'
    key=tool['key']
    assert registry.snapshot()==[tool]
    assert client.get('/api/mcp/connections').json()[0]['connected']
    assert key not in client.get('/api/projects').json()[0]['settings']['plugins']
    assert client.patch('/api/projects/personal',json={'settings':{'plugins':[key]}}).status_code==200
    assert registry.credential(registry.config()['warehouse'])==TOKEN
    path=a.DB.parent/'mcp-connections'/'warehouse.json'
    assert stat.S_IMODE(path.parent.stat().st_mode)==0o700
    assert stat.S_IMODE(path.stat().st_mode)==0o600
    for route in ('/api/mcp/connections','/api/mcp/servers','/api/plugins','/api/projects'):
        assert TOKEN not in client.get(route).text
    assert client.post('/api/mcp/connections/warehouse/connect',json={'token':ROTATED}).status_code==200
    fresh,=registry.snapshot();assert fresh['key']!=key
    assert registry.snapshot([key])==[]
    with pytest.raises(registry.McpUnavailable):registry.check_selection([key])
    assert registry.credential(registry.config()['warehouse'])==ROTATED
    assert client.delete('/api/mcp/connections/warehouse').status_code==200
    assert not path.exists() and registry.snapshot()==[]
    assert client.get('/api/mcp/servers').json()==[]
    assert client.get('/api/mcp/connections').json()[0]['connected'] is False
    assert all(method=='tools/list' for _,_,method in calls)

def test_failed_connection_does_not_persist_or_leak(manager,monkeypatch):
    client,calls=manager
    async def bad(*args):raise mcp_transport.McpTransportError(TOKEN)
    monkeypatch.setattr(mcp_transport,'rpc',bad)
    r=client.post('/api/mcp/connections/warehouse/connect',json={'token':TOKEN})
    assert r.status_code==503 and TOKEN not in r.text
    assert not (a.DB.parent/'mcp-connections'/'warehouse.json').exists()
    for body in ({'token': [TOKEN]}, {'token': TOKEN,'extra':TOKEN}, {'token':TOKEN+'\n'}):
        r=client.post('/api/mcp/connections/warehouse/connect',json=body)
        assert r.status_code==422 and TOKEN not in r.text
    r=client.post('/api/mcp/connections/warehouse/connect',content='{'+'x'*9000)
    assert r.status_code==422

def test_catalog_change_revokes_managed_connection(manager,monkeypatch):
    client,_=manager
    tool,=client.post('/api/mcp/connections/warehouse/connect',json={'token':TOKEN}).json()['tools']
    changed=json.loads(json.dumps(CATALOG));changed['servers'][0]['endpoint']='http://127.0.0.1:18092/mcp'
    monkeypatch.setenv('CREW_MCP_MANAGER_CATALOG_JSON',json.dumps(changed))
    assert registry.snapshot()==[] and registry.config()=={}
    status=client.get('/api/mcp/connections').json()[0]
    assert not status['connected'] and status['needs_reconnect']
    with pytest.raises(registry.McpUnavailable):asyncio.run(registry.prepare_call(tool,{'sku':'A'}))

def test_unsafe_credential_file_denied(manager):
    client,_=manager
    assert client.post('/api/mcp/connections/warehouse/connect',json={'token':TOKEN}).status_code==200
    path=a.DB.parent/'mcp-connections'/'warehouse.json';path.chmod(0o644)
    assert registry.snapshot()==[]
    r=client.get('/api/mcp/connections');assert r.status_code==503 and TOKEN not in r.text

def test_auth_and_origin_protect_connections(manager):
    client,calls=manager
    r=client.post('/api/mcp/connections/warehouse/connect',json={'token':TOKEN},auth=('bad','bad'))
    assert r.status_code==401
    r=client.post('/api/mcp/connections/warehouse/connect',json={'token':TOKEN},headers={'Origin':'https://evil.invalid'})
    assert r.status_code==403 and not calls

def test_old_discovery_cannot_evict_rotated_cache(manager,monkeypatch):
    async def scenario():
        monkeypatch.setattr(registry,'_MANAGER_LOCK',asyncio.Lock())
        entering,release=asyncio.Event(),asyncio.Event()
        async def rpc(endpoint,token,method,params):
            if token==TOKEN and entering.is_set():
                await release.wait()
                raise mcp_transport.McpTransportError('old discovery failed')
            return {'tools':[REMOTE]}
        monkeypatch.setattr(mcp_transport,'rpc',rpc)
        await registry.connect('warehouse',TOKEN)
        entering.set()
        old=asyncio.create_task(registry.discover('warehouse'))
        await asyncio.sleep(0)
        rotated=await registry.connect('warehouse',ROTATED)
        release.set()
        with pytest.raises(registry.McpUnavailable):await old
        assert registry.snapshot()==rotated['tools']
    asyncio.run(scenario())


@pytest.mark.parametrize('revoke',['rotation','disconnect'])
def test_managed_dispatch_receipt_and_frozen_revocation(manager,monkeypatch,revoke):
    import model_backend
    client,calls=manager
    monkeypatch.setattr(a,'lock',asyncio.Lock())
    async def rpc(endpoint,token,method,params):
        calls.append((endpoint,token,method))
        assert token in (TOKEN,ROTATED)
        if method=='tools/list':return {'tools':[REMOTE]}
        assert token==TOKEN and params=={'name':'stock','arguments':{'sku':'A'}}
        return {'content':[{'type':'text','text':'Stock: 7 '+TOKEN}]}
    monkeypatch.setattr(mcp_transport,'rpc',rpc)
    tool,=client.post('/api/mcp/connections/warehouse/connect',json={'token':TOKEN}).json()['tools']
    name=registry.alias(tool)
    assert client.patch('/api/projects/personal',json={'settings':{'plugins':[tool['key']]}}).status_code==200
    async def stream(ollama,req,messages,**kwargs):
        if any(t['function']['name']==name for t in kwargs.get('tools') or []) and not any(m.get('tool_name')==name for m in messages):
            yield {'type':'model_result','text':'','tool_calls':[{'function':{'name':name,'arguments':{'sku':'A'}}}],'metrics':{},'done_reason':'stop'}
        else:
            yield {'type':'delta','content':'Stock: 7 [M1].'}
            yield {'type':'model_result','text':'Stock: 7 [M1].','tool_calls':[],'metrics':{},'done_reason':'stop'}
    monkeypatch.setattr(model_backend,'stream_turn',stream)
    response=client.post('/api/chat',json={'model':'test','content':'How many A units are in stock?','tool_mode':'auto','context':8192})
    assert TOKEN not in response.text
    events=[json.loads(x) for x in response.text.splitlines()]
    assert events[-1]['type']=='done',events
    evidence=client.get('/api/conversations/'+events[-1]['conversation_id']).json()['messages'][-1]['evidence']
    assert evidence['runtime_receipts']==[{'tool':name,'status':'verified','source_labels':['M1']}]
    assert TOKEN not in json.dumps(evidence)
    assert sum(method=='tools/call' for _,_,method in calls)==1
    target=asyncio.run(registry.prepare_call(tool,{'sku':'A'}))
    if revoke=='rotation':
        assert client.post('/api/mcp/connections/warehouse/connect',json={'token':ROTATED}).status_code==200
    else:
        assert client.delete('/api/mcp/connections/warehouse').status_code==200
    with pytest.raises(registry.McpUnavailable):asyncio.run(registry.call(target,tool,{'sku':'A'}))
    with pytest.raises(registry.McpUnavailable):asyncio.run(registry.prepare_call(tool,{'sku':'A'}))
    assert sum(method=='tools/call' for _,_,method in calls)==1


def test_credential_dir_ignored_and_rejected_in_release(tmp_path):
    import pathlib
    import subprocess
    import sys
    root=pathlib.Path(__file__).resolve().parents[1]
    subprocess.run(['git','init','-q',str(tmp_path)],check=True)
    (tmp_path/'.gitignore').write_bytes((root/'.gitignore').read_bytes())
    path=tmp_path/'nested'/'mcp-connections'/'warehouse.json'
    path.parent.mkdir(parents=True)
    path.write_text('{"fixture":true}')
    def git(*args):
        return subprocess.run(['git','-C',str(tmp_path),*args],check=True,capture_output=True,text=True)
    assert git('check-ignore',str(path.relative_to(tmp_path))).stdout.strip()==str(path.relative_to(tmp_path))
    (tmp_path/'VERSION').write_text('0.0.0')
    script=tmp_path/'scripts'/'package_release.py'
    script.parent.mkdir();script.write_bytes((root/'scripts'/'package_release.py').read_bytes())
    git('add','.');git('add','-f',str(path.relative_to(tmp_path)))
    git('-c','user.email=test@example.invalid','-c','user.name=Test','commit','-qm','fixture')
    result=subprocess.run([sys.executable,str(script),'--output',str(tmp_path/'out')],capture_output=True,text=True)
    assert result.returncode!=0 and 'Private runtime file tracked in Git' in result.stderr
    assert not (tmp_path/'out').exists()
