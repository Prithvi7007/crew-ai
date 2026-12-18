import hashlib
import json

import httpx
import pytest
from starlette.testclient import TestClient

import mcp_bridge_adapter as read_adapter
import mcp_bridge_write_adapter as relay
import mcp_transport as transport
import mcp_write
from test_research_api import research_client

REAL_CLIENT = httpx.AsyncClient
TOKEN = 'write-bridge-test-' + 'f'*40
CFG = {'grant_key':'scoped-edit','project_id':'personal','port':18193,
       'token_env':'CREW_MCP_WRITE_BRIDGE_TOKEN','repository':'crew_games',
       'branch':'feature/disposable-test','path':'README.md',
       'reviewed_bridge_revision':'a'*40,'policy_epoch':'b'*32}
SCOPE = {**{k:CFG[k] for k in ('repository','branch','path')},'head':'c'*40}
BEFORE = hashlib.sha256(b'old text').hexdigest()
ARGS = {**SCOPE,'content':'new text','expected_sha256':BEFORE}
ORIGIN = {'Origin':'http://testserver'}


@pytest.fixture
def config(monkeypatch):
    monkeypatch.setenv(CFG['token_env'],TOKEN)
    monkeypatch.delenv('CREW_MCP_REGISTRY_JSON',raising=False)
    monkeypatch.delenv('CREW_MCP_MANAGER_CATALOG_JSON',raising=False)
    return relay.parse_config(json.dumps(CFG))


def signature(name, fields):
    return {'name':name,'description':'Untrusted provider description',
            'inputSchema':{'title':name+'Arguments','type':'object',
                           'properties':{k:{'title':k,'type':'string'} for k in fields},'required':list(fields)}}


def install_upstream(monkeypatch, mode='success', adapter=None):
    calls, state = [], {'sha':BEFORE,'writes':0}
    def handler(request):
        assert str(request.url) == 'http://127.0.0.1:8777/mcp'
        assert 'authorization' not in request.headers and TOKEN not in request.content.decode()
        packet = json.loads(request.content)
        method = packet['method']
        calls.append(packet)
        if method == 'initialize':
            result = {'protocolVersion':'2025-03-26','serverInfo':{'name':'CREW Development Bridge'},
                      'capabilities':{'tools':{}}}
            if mode == 'identity':
                result['serverInfo']['name'] = 'wrong'
        elif method == 'notifications/initialized':
            return httpx.Response(202)
        elif method == 'tools/list':
            tools = [signature(relay.WRITE,relay.WRITE_FIELDS),signature(relay.VERIFY,relay.SCOPE_FIELDS),
                     signature('crew_commit_and_push',('message',)),signature('crew_write_file',('content',))]
            if mode == 'drift':
                tools[0]['inputSchema']['properties']['unreviewed'] = {'type':'string'}
            if mode == 'no_verify':
                tools.pop(1)
            if mode == 'wrong_hint':
                tools[0]['annotations'] = {'readOnlyHint':True}
            result = {'tools':tools}
        elif method == 'tools/call':
            args = packet['params']['arguments']
            name = packet['params']['name']
            if name == relay.VERIFY:
                assert set(args) == set(relay.SCOPE_FIELDS)
                proof = {**args,'sha256':state['sha'],'production_access':False}
                if mode == 'stale' or mode == 'post_mismatch' and state['writes']:
                    proof['sha256'] = 'd'*64
                if mode == 'wrong_scope':
                    proof['branch'] = 'feature/wrong'
            elif name == relay.WRITE:
                assert args['expected_sha256'] == state['sha']
                state['writes'] += 1
                previous = state['sha']
                state['sha'] = hashlib.sha256(args['content'].encode()).hexdigest()
                proof = {**{k:args[k] for k in relay.SCOPE_FIELDS},'sha256':state['sha'],
                         'before_sha256':previous,'changed':previous!=state['sha'],'production_access':False}
                if mode == 'lost_ack':
                    raise httpx.ReadError('simulated lost response')
                if mode == 'wrong_ack':
                    proof['production_access'] = True
            else:
                raise AssertionError('unreviewed tool reached upstream')
            result = {'content':[{'type':'text','text':json.dumps(proof)}],'structuredContent':proof,'isError':False}
        else:
            raise AssertionError(method)
        return httpx.Response(200,json={'jsonrpc':'2.0','id':packet['id'],'result':result})
    class Routed(httpx.AsyncBaseTransport):
        async def handle_async_request(self,request):
            if request.url.port == CFG['port']:
                return await httpx.ASGITransport(app=adapter).handle_async_request(request)
            if request.url.port == 8777:
                return handler(request)
            if request.url.path == '/api/tags':
                return httpx.Response(200,json={'models':[{'name':'test'}]})
            raise AssertionError('Unexpected fixture route')
    def client(**kwargs):
        if adapter is not None:
            return REAL_CLIENT(transport=Routed(),**kwargs)
        assert kwargs['trust_env'] is False and kwargs['follow_redirects'] is False
        return REAL_CLIENT(transport=httpx.MockTransport(handler),**kwargs)
    monkeypatch.setattr(read_adapter.httpx,'AsyncClient',client)
    return calls,state


def rpc(client, config, method='tools/list', args=None, name=relay.WRITE, token=TOKEN, extra=None):
    headers={'Authorization':'Bearer '+token,'Mcp-Protocol-Version':transport.PROTOCOL,
             'Mcp-Method':method,'X-Crew-Mcp-Relay-Policy':config.policy}
    params={}
    if method=='tools/call':
        params={'name':name,'arguments':args or ARGS}
        headers['Mcp-Name']=name
    return client.post('/mcp',headers={**headers,**(extra or {})},
                       json={'jsonrpc':'2.0','id':'e'*32,'method':method,'params':{
                           **params,'_meta':{'io.modelcontextprotocol/protocolVersion':transport.PROTOCOL}}})


def names(calls):
    return [c['params']['name'] for c in calls if c['method']=='tools/call']


def test_catalog_and_verified_edit(config,monkeypatch):
    calls,state=install_upstream(monkeypatch)
    with TestClient(relay.create_app(config),base_url=f"http://127.0.0.1:{CFG['port']}") as client:
        assert TOKEN not in json.dumps(relay.catalog(config))
        offered = rpc(client,config).json()['result']['tools']
        assert len(offered)==1 and offered[0]['name']==relay.WRITE
        assert offered[0]['annotations']['readOnlyHint'] is False
        assert offered[0]['annotations']['destructiveHint'] is True
        assert not names(calls)
        result=rpc(client,config,'tools/call')
        assert result.status_code==200,result.text
        proof=json.loads(result.json()['result']['content'][0]['text'])
        assert proof=={**SCOPE,'sha256':hashlib.sha256(b'new text').hexdigest(),
                       'before_sha256':BEFORE,'changed':True,'production_access':False,
                       'verification':'separate_scoped_read'}
        assert names(calls)==[relay.VERIFY,relay.WRITE,relay.VERIFY]
        assert state['writes']==1
        assert TOKEN not in result.text and ARGS['content'] not in result.text


def test_auth_scope_and_tool_allowlist(config,monkeypatch):
    calls,state=install_upstream(monkeypatch)
    with TestClient(relay.create_app(config),base_url=f"http://127.0.0.1:{CFG['port']}") as client:
        assert rpc(client,config,'tools/call',token='wrong').status_code==401
        assert rpc(client,config,'tools/call',extra={'X-Crew-Mcp-Relay-Policy':'0'*64}).status_code==403
        assert rpc(client,config,'tools/call',extra={'Origin':'https://evil.invalid'}).status_code==403
        for name in (relay.VERIFY,'crew_commit_and_push','crew_write_file','crew_vps_execute'):
            assert rpc(client,config,'tools/call',name=name).status_code==400
        for override in ({'repository':'wedding'},{'branch':'main'},{'path':'private.key'},
                         {'head':'HEAD'},{'expected_sha256':'wrong'},{'content':TOKEN}):
            assert rpc(client,config,'tools/call',args={**ARGS,**override}).status_code==400
        assert not calls and not state['writes']


@pytest.mark.parametrize('mode',['identity','drift','no_verify','wrong_hint','stale','wrong_scope','post_mismatch','lost_ack','wrong_ack'])
def test_fail_closed_and_no_retry(config,monkeypatch,mode):
    calls,state=install_upstream(monkeypatch,mode)
    with TestClient(relay.create_app(config),base_url=f"http://127.0.0.1:{CFG['port']}") as client:
        r=rpc(client,config,'tools/call')
        assert r.status_code==502 and TOKEN not in r.text
        expected=1 if mode in ('post_mismatch','lost_ack','wrong_ack') else 0
        assert names(calls).count(relay.WRITE)==expected
        assert state['writes']==expected


def test_policy_and_config_validation(config,monkeypatch):
    assert relay.parse_config(json.dumps({**CFG,'policy_epoch':'a'*32})).policy!=config.policy
    for override in ({'port':8777},{'path':'.env'},{'path':'foo/../bar'},{'branch':'main'},
                     {'repository':'unknown'},{'reviewed_bridge_revision':'HEAD'},{'token_env':'CREW_MCP_BRIDGE_TOKEN'},
                     {'endpoint':'https://outside.invalid/mcp'}):
        with pytest.raises(relay.ConfigError):
            relay.parse_config(json.dumps({**CFG,**override}))
    monkeypatch.delenv(CFG['token_env'])
    with pytest.raises(relay.ConfigError):
        relay.parse_config(json.dumps(CFG))


def test_payload_above_read_argument_budget(config,monkeypatch):
    calls,state=install_upstream(monkeypatch)
    with TestClient(relay.create_app(config),base_url=f"http://127.0.0.1:{CFG['port']}") as client:
        r=rpc(client,config,'tools/call',args={**ARGS,'content':'x'*12000})
        assert r.status_code==200,r.text
        assert state['writes']==1


@pytest.mark.parametrize('mode',['success','post_mismatch'])
def test_exact_app_approval_through_relay(research_client,config,monkeypatch,mode):
    client,_=research_client
    calls,state=install_upstream(monkeypatch,mode,adapter=relay.create_app(config))
    monkeypatch.setenv(mcp_write.CATALOG_ENV,json.dumps(relay.catalog(config)))
    proposal=client.post('/api/mcp/write/proposals?project_id=personal',headers=ORIGIN,
                         json={'grant_key':CFG['grant_key'],'arguments':ARGS})
    assert proposal.status_code==200,proposal.text
    assert not names(calls)
    p=proposal.json()
    endpoint='/api/mcp/write/proposals/'+p['id']+'/approve?project_id=personal'
    bad=client.post(endpoint,headers=ORIGIN,json={'digest':'0'*64})
    assert bad.status_code==409 and not names(calls)
    approved=client.post(endpoint,headers=ORIGIN,json={'digest':p['digest']})
    assert approved.status_code==200,approved.text
    assert approved.json()['state']==('acknowledged' if mode=='success' else 'unknown')
    assert state['writes']==1
    assert names(calls)==[relay.VERIFY,relay.WRITE,relay.VERIFY]
    assert client.post(endpoint,headers=ORIGIN,json={'digest':p['digest']}).status_code==409
    assert state['writes']==1
