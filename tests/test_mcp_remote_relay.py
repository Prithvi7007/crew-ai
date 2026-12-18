import asyncio
import json

import httpx
import pytest
from starlette.testclient import TestClient

import mcp_remote_relay as relay
import mcp_transport as transport
import mcp_registry as registry
from test_mcp_manager import CATALOG, REMOTE, SCHEMA

URL='https://tools.example.com/api/mcp'
IP='93.184.216.34'
UPSTREAM='upstream-secret-token'
INGRESS='relay-secret-token'
CONFIG={'server':CATALOG['servers'][0],'policy_epoch':'a'*32,
        'upstream':{'url':URL,'ipv4':IP,'token_env':'CREW_MCP_UPSTREAM_TOKEN'}}

@pytest.fixture
def settings(monkeypatch):
    monkeypatch.setenv('CREW_MCP_WAREHOUSE_TOKEN',INGRESS)
    monkeypatch.setenv('CREW_MCP_UPSTREAM_TOKEN',UPSTREAM)
    return relay.parse_config(json.dumps(CONFIG))

@pytest.mark.parametrize('url,ip',[
    ('http://tools.example.com/mcp',IP),
    ('https://localhost/mcp',IP),
    ('https://127.0.0.1/mcp',IP),
    ('https://tools.example.com:8443/mcp',IP),
    ('https://user@tools.example.com/mcp',IP),
    (URL+'?x=1',IP),(URL+'#fragment',IP),
    ('https://tools.example.com/a/../mcp',IP),
    (URL,'127.0.0.1'),(URL,'169.254.169.254'),(URL,'10.0.0.1'),
    (URL,'100.64.0.1'),(URL,'224.0.0.1'),(URL,'192.0.2.1'),
    (URL,'::1'),(URL,'240.0.0.1'),
])
def test_invalid_egress_policy(monkeypatch,url,ip):
    monkeypatch.setenv('CREW_MCP_WAREHOUSE_TOKEN',INGRESS)
    monkeypatch.setenv('CREW_MCP_UPSTREAM_TOKEN',UPSTREAM)
    with pytest.raises(relay.RelayConfigError):
        relay.parse_config(json.dumps({**CONFIG,'upstream':{**CONFIG['upstream'],'url':url,'ipv4':ip}}))

def test_remote_transport_pins_ip_and_tls_hostname(settings,monkeypatch):
    original=httpx.AsyncClient
    requests=[]
    def handler(request):
        requests.append(request)
        assert str(request.url)=='https://'+IP+'/api/mcp'
        assert request.headers['host']=='tools.example.com'
        assert request.extensions['sni_hostname']=='tools.example.com'
        assert request.headers['authorization']=='Bearer '+UPSTREAM
        assert INGRESS not in str(request.headers)
        data=json.loads(request.content)
        return httpx.Response(200,json={'jsonrpc':'2.0','id':data['id'],'result':{'tools':[REMOTE]}})
    def client(**kwargs):
        assert kwargs['trust_env'] is False
        assert kwargs['follow_redirects'] is False
        assert kwargs.get('verify',True) is True
        return original(transport=httpx.MockTransport(handler),**kwargs)
    monkeypatch.setattr(transport.httpx,'AsyncClient',client)
    assert asyncio.run(relay.remote_rpc(settings,'tools/list',{}))['tools']==[REMOTE]
    assert len(requests)==1

def request(client,method='tools/list',params=None,token=INGRESS,**headers):
    params=params or {}
    h={'Authorization':'Bearer '+token,'Mcp-Protocol-Version':transport.PROTOCOL,
       'Mcp-Method':method,'X-Crew-Mcp-Relay-Policy':registry.digest(CONFIG)}
    if method=='tools/call':h['Mcp-Name']=params.get('name','')
    return client.post('/mcp',headers={**h,**headers},json={
        'jsonrpc':'2.0','id':'a'*32,'method':method,
        'params':{**params,'_meta':{'io.modelcontextprotocol/protocolVersion':transport.PROTOCOL,
           'io.modelcontextprotocol/clientInfo':{'name':'CREW AI','version':'0.12-dev'}}}})

def test_gateway_filters_and_verifies_before_dispatch(settings,monkeypatch):
    calls=[]
    async def rpc(config,method,params):
        calls.append((method,params))
        if method=='tools/list':
            return {'tools':[REMOTE,{**REMOTE,'name':'write_stock'}]}
        return {'content':[{'type':'text','text':'Stock: 7'}]}
    monkeypatch.setattr(relay,'remote_rpc',rpc)
    with TestClient(relay.create_app(settings),base_url='http://127.0.0.1:18091') as client:
        assert request(client,token='bad').status_code==401
        assert request(client,Origin='https://evil.example').status_code==403
        assert request(client,method='resources/list').status_code==400
        assert request(client,method='tools/call',params={'name':'write_stock','arguments':{}}).status_code==400
        assert request(client,method='tools/call',params={'name':'stock','arguments':{'sku':'A','url':'http://127.0.0.1'}}).status_code==400
        for secret in (INGRESS,UPSTREAM):
            assert request(client,method='tools/call',params={'name':'stock','arguments':{'sku':'accidental '+secret}}).status_code==400
        assert calls==[]
        listed=request(client)
        assert listed.status_code==200,listed.text
        tools=listed.json()['result']['tools']
        assert [t['name'] for t in tools]==['stock']
        assert tools[0]['description']==CATALOG['servers'][0]['tools'][0]['description']
        r=request(client,method='tools/call',params={'name':'stock','arguments':{'sku':'A'}})
        assert r.status_code==200 and r.json()['result']['content'][0]['text']=='Stock: 7'
        assert [c[0] for c in calls]==['tools/list','tools/list','tools/call']

@pytest.mark.parametrize('mode',['schema_drift','write_hint','secret','timeout','remote_error'])
def test_gateway_fails_closed(settings,monkeypatch,mode):
    calls=[]
    async def rpc(config,method,params):
        calls.append(method)
        if method=='tools/list':
            if mode=='timeout':raise TimeoutError()
            if mode=='remote_error':raise transport.McpTransportError(UPSTREAM)
            tool=REMOTE
            if mode=='schema_drift':tool={**REMOTE,'inputSchema':{**SCHEMA,'required':[]}}
            if mode=='write_hint':tool={**REMOTE,'annotations':{'readOnlyHint':False}}
            return {'tools':[tool]}
        return {'content':[{'type':'text','text':'error '+UPSTREAM}]}
    monkeypatch.setattr(relay,'remote_rpc',rpc)
    with TestClient(relay.create_app(settings),base_url='http://127.0.0.1:18091') as client:
        r=request(client,method='tools/call',params={'name':'stock','arguments':{'sku':'A'}})
        assert r.status_code==502 and UPSTREAM not in r.text and INGRESS not in r.text
        assert calls.count('tools/call')==(1 if mode=='secret' else 0)

def test_policy_digest_changes_on_endpoint_and_epoch(settings,monkeypatch):
    changed=relay.parse_config(json.dumps({**CONFIG,'upstream':{**CONFIG['upstream'],'url':'https://other.example.com/mcp'}}))
    assert changed.policy!=settings.policy
    assert relay.parse_config(json.dumps({**CONFIG,'policy_epoch':'b'*32})).policy!=settings.policy
    for invalid in ('bad',None,'a'*63):
        entry={**CONFIG['server'],'relay_policy':invalid}
        with pytest.raises(registry.McpUnavailable):registry.parse_config(json.dumps({'servers':[entry]}))
    first=registry.parse_config(json.dumps({'servers':[{**CONFIG['server'],'relay_policy':settings.policy}]}))['warehouse']
    second=registry.parse_config(json.dumps({'servers':[{**CONFIG['server'],'relay_policy':changed.policy}]}))['warehouse']
    assert registry.catalog_hash(first)!=registry.catalog_hash(second)
    assert first.tools[0]['key']!=second.tools[0]['key']


def test_managed_connection_via_relay_and_revocation(settings,monkeypatch,tmp_path):
    monkeypatch.setenv('CREW_AI_DB',str(tmp_path/'chat.db'))
    monkeypatch.delenv('CREW_MCP_REGISTRY_JSON',raising=False)
    entry={**CONFIG['server'],'relay_policy':settings.policy}
    monkeypatch.setenv('CREW_MCP_MANAGER_CATALOG_JSON',json.dumps({'servers':[entry]}))
    monkeypatch.setattr(registry,'_CACHE',{})
    monkeypatch.setattr(registry,'_MANAGER_LOCK',asyncio.Lock())
    upstream=[]
    async def upstream_rpc(config,method,params):
        upstream.append(method)
        if method=='tools/list':return {'tools':[REMOTE]}
        return {'content':[{'type':'text','text':'Stock: 7'}]}
    monkeypatch.setattr(relay,'remote_rpc',upstream_rpc)
    app=relay.create_app(settings)
    original=httpx.AsyncClient
    monkeypatch.setattr(transport.httpx,'AsyncClient',lambda **kw:original(transport=httpx.ASGITransport(app=app),**kw))
    async def scenario():
        connected=await registry.connect('warehouse',INGRESS)
        tool,=connected['tools']
        registry.check_selection([tool['key']])
        target=await registry.prepare_call(tool,{'sku':'A'})
        result=await registry.call(target,tool,{'sku':'A'})
        assert 'Stock: 7' in json.dumps(result)
        assert upstream==['tools/list','tools/list','tools/list','tools/call']
        # A replaced upstream relay must independently reject the old policy.
        replacement=relay.parse_config(json.dumps({**CONFIG,'policy_epoch':'c'*32}))
        new_app=relay.create_app(replacement)
        monkeypatch.setattr(transport.httpx,'AsyncClient',lambda **kw:original(transport=httpx.ASGITransport(app=new_app),**kw))
        with pytest.raises(transport.McpTransportError):await registry.call(target,tool,{'sku':'A'})
        with pytest.raises(registry.McpUnavailable):await registry.prepare_call(tool,{'sku':'A'})
        assert upstream.count('tools/call')==1
        monkeypatch.setenv('CREW_MCP_MANAGER_CATALOG_JSON',json.dumps({'servers':[{**entry,'relay_policy':replacement.policy}]}))
        assert not registry.connections()[0]['connected']
        with pytest.raises(registry.McpUnavailable):await registry.prepare_call(tool,{'sku':'A'})
        new=await registry.connect('warehouse',INGRESS)
        assert new['tools'][0]['key']!=tool['key']
        await registry.disconnect('warehouse')
        assert registry.snapshot()==[]
    asyncio.run(scenario())


def test_pinned_https_performs_real_hostname_validation(settings,monkeypatch,tmp_path):
    """Test-only local TLS fixture. Production config explicitly refuses loopback IPs."""
    from dataclasses import replace
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import ssl
    import subprocess
    import threading

    cert,key=tmp_path/'cert.pem',tmp_path/'key.pem'
    subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-nodes','-days','2',
                    '-subj','/CN=tools.example.com','-addext','subjectAltName=DNS:tools.example.com',
                    '-keyout',str(key),'-out',str(cert)],check=True,capture_output=True)
    received=[]
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            payload=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            received.append(self.headers['Host'])
            data=json.dumps({'jsonrpc':'2.0','id':payload['id'],'result':{'tools':[REMOTE]}}).encode()
            self.send_response(200);self.send_header('Content-Type','application/json')
            self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)
        def log_message(self,*args):pass
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
    ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER);ctx.load_cert_chain(cert,key)
    names=[]
    ctx.set_servername_callback(lambda _sock,name,_ctx:names.append(name))
    server.socket=ctx.wrap_socket(server.socket,server_side=True)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    original=httpx.AsyncClient
    trusted=ssl.create_default_context(cafile=str(cert))
    monkeypatch.setattr(transport.httpx,'AsyncClient',lambda **kw:original(verify=trusted,**kw))
    target=replace(settings,ip_url=f'https://127.0.0.1:{server.server_port}/api/mcp')
    try:
        assert asyncio.run(relay.remote_rpc(target,'tools/list',{}))['tools']==[REMOTE]
        with pytest.raises(transport.McpTransportError):
            asyncio.run(relay.remote_rpc(replace(target,hostname='wrong.example.com'),'tools/list',{}))
        assert names==['tools.example.com','wrong.example.com']
        assert received==['tools.example.com']
    finally:
        server.shutdown();server.server_close();thread.join(timeout=3)


def test_relay_rejects_malformed_or_mismatched_requests(settings,monkeypatch):
    async def forbidden(*args):raise AssertionError('No upstream traffic allowed')
    monkeypatch.setattr(relay,'remote_rpc',forbidden)
    with TestClient(relay.create_app(settings),base_url='http://127.0.0.1:18091') as client:
        assert request(client,**{'X-Crew-Mcp-Relay-Policy':'0'*64}).status_code==403
        assert request(client,**{'Mcp-Protocol-Version':'2025-11-25'}).status_code==400
        assert request(client,**{'Mcp-Method':'tools/call'}).status_code==400
        assert request(client,**{'Host':'evil.example'}).status_code==403
        assert request(client,method='tools/call',params={'name':'stock','arguments':[]}).status_code==400
        assert request(client,method='tools/call',params={'name':'stock','arguments':{'sku':'A'}},**{'Mcp-Name':'different'}).status_code==400
        headers={'Authorization':'Bearer '+INGRESS,'Content-Type':'application/json','Mcp-Protocol-Version':transport.PROTOCOL,'X-Crew-Mcp-Relay-Policy':settings.policy}
        assert client.post('/mcp',headers=headers,content=b'x'*65537).status_code==413
        assert client.post('/mcp',headers=headers,content=b'{"jsonrpc":"2.0","jsonrpc":"2.0"}').status_code==400

@pytest.mark.parametrize('mode',['redirect','sse','wrong_id'])
def test_remote_unsupported_response_is_not_retried(settings,monkeypatch,mode):
    original=httpx.AsyncClient
    calls=[]
    def handler(request):
        calls.append(str(request.url))
        if mode=='redirect':return httpx.Response(307,headers={'Location':'http://169.254.169.254/latest/meta-data/'})
        if mode=='sse':return httpx.Response(200,headers={'Content-Type':'text/event-stream'},text='data: '+UPSTREAM)
        return httpx.Response(200,json={'jsonrpc':'2.0','id':'wrong','result':{'content':[{'type':'text','text':UPSTREAM}]}})
    monkeypatch.setattr(transport.httpx,'AsyncClient',lambda **kw:original(transport=httpx.MockTransport(handler),**kw))
    with pytest.raises(transport.McpTransportError) as failure:
        asyncio.run(relay.remote_rpc(settings,'tools/call',{'name':'stock','arguments':{'sku':'A'}}))
    assert len(calls)==1 and UPSTREAM not in str(failure.value)

@pytest.mark.parametrize('token',[None,INGRESS,'with space',''])
def test_upstream_secret_must_be_distinct_and_valid(settings,monkeypatch,token):
    if token is None:monkeypatch.delenv('CREW_MCP_UPSTREAM_TOKEN')
    else:monkeypatch.setenv('CREW_MCP_UPSTREAM_TOKEN',token)
    with pytest.raises(relay.RelayConfigError):relay.parse_config(json.dumps(CONFIG))


def test_disconnected_client_does_not_dispatch(settings,monkeypatch):
    async def forbidden(*args):raise AssertionError('No upstream traffic allowed')
    monkeypatch.setattr(relay,'remote_rpc',forbidden)
    app=relay.create_app(settings)
    headers=[(k.encode(),v.encode()) for k,v in {
        'host':'127.0.0.1:18091','authorization':'Bearer '+INGRESS,
        'content-type':'application/json','mcp-protocol-version':transport.PROTOCOL,
        'x-crew-mcp-relay-policy':settings.policy}.items()]
    sent=[]
    async def receive():return {'type':'http.disconnect'}
    async def send(event):sent.append(event)
    scope={'type':'http','asgi':{'version':'3.0'},'http_version':'1.1',
           'method':'POST','scheme':'http','path':'/mcp','raw_path':b'/mcp',
           'query_string':b'','headers':headers,'client':('127.0.0.1',12345),
           'server':('127.0.0.1',18091)}
    asyncio.run(app(scope,receive,send))
    assert sent[0]['status']==400
