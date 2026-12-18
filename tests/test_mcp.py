import asyncio
import json
import httpx
import pytest
import mcp_registry as registry
import mcp_transport as transport
import runtime_permissions
import runtime_catalog
import app as a
import model_backend
from test_research_api import research_client

SCHEMA={'type':'object','properties':{'sku':{'type':'string'}},'required':['sku'],'additionalProperties':False}
ENDPOINT='http://127.0.0.1:18091/mcp'
TOKEN='private-test-credential'
REMOTE={'name':'stock','inputSchema':SCHEMA,'annotations':{'readOnlyHint':True},'description':'untrusted description'}

@pytest.fixture
def configured(monkeypatch):
    config={'servers':[{'id':'warehouse','endpoint':ENDPOINT,'token_env':'CREW_MCP_WAREHOUSE_TOKEN','tools':[{'name':'stock','description':'Read stock by SKU','input_schema':SCHEMA,'read_only':True}]}]}
    monkeypatch.setenv('CREW_MCP_REGISTRY_JSON',json.dumps(config))
    monkeypatch.setenv('CREW_MCP_WAREHOUSE_TOKEN',TOKEN)
    monkeypatch.setattr(registry,'_CACHE',{})
    return config

def test_transport_headers_and_strict_ack(monkeypatch):
    original=httpx.AsyncClient
    calls=[]
    def handler(request):
        data=json.loads(request.content)
        calls.append(data)
        assert request.headers['authorization']=='Bearer '+TOKEN
        assert request.headers['mcp-protocol-version']==transport.PROTOCOL
        assert request.headers['mcp-method']=='tools/call'
        assert request.headers['mcp-name']=='stock'
        assert data['params']['_meta']['io.modelcontextprotocol/protocolVersion']==transport.PROTOCOL
        return httpx.Response(200,json={'jsonrpc':'2.0','id':data['id'],'result':{'content':[{'type':'text','text':'7'}]}})
    def client(**kw):
        assert kw['trust_env'] is False and kw['follow_redirects'] is False
        return original(transport=httpx.MockTransport(handler),**kw)
    monkeypatch.setattr(transport.httpx,'AsyncClient',client)
    result=asyncio.run(transport.rpc(ENDPOINT,TOKEN,'tools/call',{'name':'stock','arguments':{'sku':'A'}}))
    assert result['content'][0]['text']=='7' and len(calls)==1

@pytest.mark.parametrize('bad',['redirect','wrong_id','duplicate','huge','sse','input'])
def test_unsuitable_transport_response_denied(monkeypatch,bad):
    original=httpx.AsyncClient
    def handler(request):
        rid=json.loads(request.content)['id']
        if bad=='redirect':return httpx.Response(307,headers={'Location':'http://evil.invalid'})
        if bad=='wrong_id':return httpx.Response(200,json={'jsonrpc':'2.0','id':'wrong','result':{}})
        if bad=='duplicate':return httpx.Response(200,content=b'{"id":"x","id":"y"}',headers={'Content-Type':'application/json'})
        if bad=='huge':return httpx.Response(200,content=b'x'*(transport.MAX_RESPONSE+1),headers={'Content-Type':'application/json'})
        if bad=='sse':return httpx.Response(200,content=b'data: {}',headers={'Content-Type':'text/event-stream'})
        return httpx.Response(200,json={'jsonrpc':'2.0','id':rid,'result':{'resultType':'input_required'}})
    monkeypatch.setattr(transport.httpx,'AsyncClient',lambda **kw:original(transport=httpx.MockTransport(handler),**kw))
    with pytest.raises(transport.McpTransportError) as exc:
        asyncio.run(transport.rpc(ENDPOINT,TOKEN,'tools/list',{}))
    assert TOKEN not in str(exc.value)

def test_registry_rejects_untrusted_endpoints_and_missing_discovery(configured,monkeypatch):
    assert registry.snapshot()==[]
    tool=registry.config()['warehouse'].tools[0]
    with pytest.raises(registry.McpUnavailable):registry.check_selection([tool['key']])
    configured['servers'][0]['endpoint']='http://example.com:18091/mcp'
    monkeypatch.setenv('CREW_MCP_REGISTRY_JSON',json.dumps(configured))
    with pytest.raises(registry.McpUnavailable):registry.config()

@pytest.mark.parametrize('mode',['success','schema_drift','revoked','ambiguous'])
def test_mcp_workflow(configured,research_client,monkeypatch,mode):
    client,_=research_client
    monkeypatch.setattr(a,'lock',asyncio.Lock())
    calls=[];discovery_count=0
    async def rpc(endpoint,token,method,params):
        nonlocal discovery_count
        assert (endpoint,token)==(ENDPOINT,TOKEN)
        calls.append(method)
        if method=='tools/list':
            discovery_count+=1
            if discovery_count>1 and mode=='schema_drift':
                return {'tools':[{**REMOTE,'inputSchema':{**SCHEMA,'required':[]}}]}
            if discovery_count>1 and mode=='revoked':
                with a.db() as c:
                    settings=json.loads(c.execute("SELECT settings FROM projects WHERE id='personal'").fetchone()[0])
                    settings['plugins']=[]
                    c.execute("UPDATE projects SET settings=? WHERE id='personal'",(json.dumps(settings),))
            return {'tools':[REMOTE,{'name':'unapproved','inputSchema':SCHEMA,'annotations':{'readOnlyHint':True}}]}
        assert params=={'name':'stock','arguments':{'sku':'A'}}
        if mode=='ambiguous':raise transport.McpTransportError('simulated missing acknowledgement')
        return {'content':[{'type':'text','text':'Stock: 7 '+TOKEN}]}
    monkeypatch.setattr(transport,'rpc',rpc)
    assert client.get('/api/mcp/servers').json()==[{'id':'warehouse','approved_tools':1}]
    response=client.post('/api/mcp/servers/warehouse/discover')
    assert response.status_code==200,response.text
    tool,=response.json();name=registry.alias(tool)
    assert tool['description']=='Read stock by SKU' and TOKEN not in response.text
    assert client.patch('/api/projects/personal',json={'settings':{'plugins':[tool['key']]}}).status_code==200
    async def stream(ollama,req,messages,**kwargs):
        names=[t['function']['name'] for t in kwargs.get('tools') or []]
        if not any(m.get('tool_name')==name for m in messages) and names:
            assert names==[name]
            yield {'type':'model_result','text':'','tool_calls':[{'function':{'name':name,'arguments':{'sku':'A'}}}],'metrics':{},'done_reason':'stop'}
        else:
            text='Stock: 7 [M1].' if mode=='success' else 'Could not verify stock.'
            yield {'type':'delta','content':text}
            yield {'type':'model_result','text':text,'tool_calls':[],'metrics':{},'done_reason':'stop'}
    monkeypatch.setattr(model_backend,'stream_turn',stream)
    response=client.post('/api/chat',json={'model':'test','content':'How many A units are in stock?','tool_mode':'auto','context':8192})
    assert TOKEN not in response.text
    events=[json.loads(x) for x in response.text.splitlines()]
    if mode=='ambiguous':
        assert calls.count('tools/call')==1
        assert events[-1]['type']!='done'
    else:
        assert events[-1]['type']=='done',events
        ev=client.get('/api/conversations/'+events[-1]['conversation_id']).json()['messages'][-1]['evidence']
        assert TOKEN not in json.dumps(ev)
        if mode=='success':
            assert calls==['tools/list','tools/list','tools/call']
            assert ev['runtime_receipts']==[{'tool':name,'status':'verified','source_labels':['M1']}]
        else:
            assert calls==['tools/list','tools/list']
            assert not any(r['status']=='verified' for r in ev['runtime_receipts'])

def test_exact_scope_required(configured):
    tool=registry.config()['warehouse'].tools[0]
    name=registry.alias(tool)
    decl=runtime_catalog.declaration(name,[],[tool])
    kw=dict(offered_names=[name],frozen_grants=[tool['key']],live_grants=[tool['key']],declaration=decl,frozen_plugins=[tool],live_plugins=[tool])
    assert not runtime_permissions.decide(name,**kw,frozen_scope=['different']).allowed
    assert runtime_permissions.decide(name,**kw,frozen_scope=[tool['key']]).allowed
