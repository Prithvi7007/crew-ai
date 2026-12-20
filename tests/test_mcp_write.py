import asyncio
import json
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest
import app as a
import mcp_transport
import mcp_write
from test_research_api import research_client

TOKEN = 'reviewed-write-relay-secret-' + 'a' * 32
ROTATED = 'reviewed-write-relay-secret-' + 'b' * 32
SCHEMA = {'type': 'object', 'additionalProperties': False, 'properties': {
    'repository': {'type': 'string'}, 'branch': {'type': 'string'},
    'path': {'type': 'string'}, 'content': {'type': 'string'}, 'expected_sha256': {'type': 'string'}},
    'required': ['repository', 'branch', 'path', 'content', 'expected_sha256']}
GRANT = {'key': 'feature-edit', 'project_id': 'personal', 'endpoint': 'http://127.0.0.1:18191/mcp',
    'token_env': 'CREW_MCP_WRITE_TEST_TOKEN', 'relay_policy': 'a' * 64, 'tool_name': 'write_file',
    'description': 'Review a file edit on a scoped feature branch', 'input_schema': SCHEMA,
    'fixed_arguments': {'repository': 'example/demo', 'branch': 'feature/test', 'path': 'docs/test.md'}}
ARGS = {**GRANT['fixed_arguments'], 'content': 'new text', 'expected_sha256': 'c' * 64}
REMOTE = {'name': 'write_file', 'inputSchema': SCHEMA, 'annotations': {'readOnlyHint': False}}
ORIGIN = {'Origin': 'http://testserver'}
BASE = '/api/mcp/write/proposals'


@pytest.fixture
def setup(research_client, monkeypatch):
    client, _ = research_client
    monkeypatch.setenv(mcp_write.CATALOG_ENV, json.dumps({'grants': [GRANT]}))
    monkeypatch.setenv(GRANT['token_env'], TOKEN)
    monkeypatch.delenv('CREW_MCP_REGISTRY_JSON', raising=False)
    monkeypatch.delenv('CREW_MCP_MANAGER_CATALOG_JSON', raising=False)
    calls = []
    async def fake_rpc(endpoint, token, method, params, *, relay_policy=None):
        assert endpoint == GRANT['endpoint'] and token in (TOKEN, ROTATED)
        assert relay_policy == GRANT['relay_policy']
        calls.append((method, params))
        if method == 'tools/list':
            await asyncio.sleep(.01)
            return {'tools': [REMOTE]}
        return {'isError': False, 'content': [{'type': 'text', 'text': TOKEN + ' changed'}]}
    monkeypatch.setattr(mcp_transport, 'rpc', fake_rpc)
    return client, calls


def propose(client, args=ARGS, project='personal', headers=ORIGIN):
    return client.post(BASE, params={'project_id': project}, headers=headers,
                       json={'grant_key': GRANT['key'], 'arguments': args})


def approval(client, proposal, digest=None, project='personal', headers=ORIGIN):
    return client.post(BASE+'/'+proposal['id']+'/approve', params={'project_id': project},
                       headers=headers, json={'digest': digest or proposal['digest']})


def writes(calls):
    return [params for method, params in calls if method == 'tools/call']


def test_default_deny_and_catalog_not_in_model_tools(setup, monkeypatch):
    client, calls = setup
    monkeypatch.delenv(mcp_write.CATALOG_ENV)
    assert client.get('/api/mcp/write/grants?project_id=personal').json() == []
    assert propose(client).status_code == 403
    assert not calls
    assert GRANT['key'] not in client.get('/api/plugins').text
    assert client.patch('/api/projects/personal', json={'settings': {'plugins': [GRANT['key']]}}).status_code == 422


def test_exact_approval_scope_and_receipt(setup):
    client, calls = setup
    listed = client.get('/api/mcp/write/grants?project_id=personal')
    assert listed.status_code == 200 and GRANT['key'] in listed.text
    assert TOKEN not in listed.text and GRANT['endpoint'] not in listed.text
    assert propose(client, {**ARGS, 'branch': 'main'}).status_code == 403
    assert propose(client, {**ARGS, 'content': TOKEN}).status_code == 403
    assert propose(client, headers={}).status_code == 403
    other = client.post('/api/projects', json={'name': 'Other'}).json()['id']
    assert propose(client, project=other).status_code == 403
    r = propose(client)
    assert r.status_code == 200, r.text
    p = r.json()
    assert p['state'] == 'pending' and p['arguments'] == ARGS
    assert len(p['digest']) == 64 and not writes(calls)
    assert propose(client).status_code == 409
    assert approval(client, p, '0'*64).status_code == 409
    assert approval(client, p, project=other).status_code == 404
    assert approval(client, p, headers={}).status_code == 403
    assert not writes(calls)
    r = approval(client, p)
    assert r.status_code == 200, r.text
    assert r.json()['state'] == 'acknowledged' and len(r.json()['result_digest']) == 64
    assert TOKEN not in r.text
    assert writes(calls) == [{'name': GRANT['tool_name'], 'arguments': ARGS}]
    assert approval(client, p).status_code == 409
    receipt = client.get(BASE+'/'+p['id'], params={'project_id': 'personal'}).json()
    assert receipt == r.json()
    assert client.get(BASE+'/'+p['id'], params={'project_id': other}).status_code == 404
    assert len(writes(calls)) == 1


@pytest.mark.parametrize('change', ['rotation', 'policy', 'revocation', 'expiry', 'tamper', 'drift'])
def test_deny_stale_proposal(setup, monkeypatch, change):
    client, calls = setup
    p = propose(client).json()
    if change == 'rotation':
        monkeypatch.setenv(GRANT['token_env'], ROTATED)
    elif change == 'policy':
        monkeypatch.setenv(mcp_write.CATALOG_ENV, json.dumps({'grants': [{**GRANT, 'relay_policy': 'b'*64}]}))
    elif change == 'revocation':
        monkeypatch.delenv(mcp_write.CATALOG_ENV)
    elif change == 'expiry':
        with closing(a.db()) as c, c:
            c.execute('UPDATE mcp_write_proposals SET expires=? WHERE id=?', (time.time()-1, p['id']))
    elif change == 'tamper':
        with closing(a.db()) as c, c:
            c.execute('UPDATE mcp_write_proposals SET arguments=? WHERE id=?', (json.dumps({**ARGS, 'content':'changed'}), p['id']))
    else:
        async def drift(*args, **kwargs):
            return {'tools': [{**REMOTE, 'annotations': {'readOnlyHint': True}}]}
        monkeypatch.setattr(mcp_transport, 'rpc', drift)
    assert approval(client, p).status_code in (403, 409)
    assert not writes(calls)


@pytest.mark.parametrize('outcome', ['lost', 'error', 'malformed'])
def test_unknown_no_automatic_or_duplicate_retry(setup, monkeypatch, outcome):
    client, calls = setup
    p = propose(client).json()
    async def uncertain(endpoint, token, method, params, **kwargs):
        calls.append((method, params))
        if method == 'tools/list':
            return {'tools': [REMOTE]}
        if outcome == 'lost':
            raise mcp_transport.McpTransportError(TOKEN)
        if outcome == 'error':
            return {'isError': True, 'content': [{'type':'text','text':TOKEN}]}
        return {'content': []}
    monkeypatch.setattr(mcp_transport, 'rpc', uncertain)
    result = approval(client, p)
    assert result.status_code == 200 and result.json()['state'] == 'unknown'
    assert TOKEN not in result.text
    assert approval(client, p).status_code == 409
    assert propose(client).status_code == 409
    assert len(writes(calls)) == 1


def test_concurrent_approvals_only_one_call(setup):
    client, calls = setup
    p = propose(client).json()
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [f.result() for f in [pool.submit(approval, client, p), pool.submit(approval, client, p)]]
    assert sorted(r.status_code for r in results) == [200, 409]
    assert len(writes(calls)) == 1


def test_interrupted_dispatch_is_never_replayed(setup):
    client, calls = setup
    p = propose(client).json()
    with closing(a.db()) as c, c:
        c.execute("UPDATE mcp_write_proposals SET state='dispatching' WHERE id=?", (p['id'],))
    assert client.get(BASE+'/'+p['id']+'?project_id=personal').json()['state'] == 'dispatching_or_unknown'
    assert approval(client, p).status_code == 409
    assert propose(client).status_code == 409
    assert not writes(calls)


def test_invalid_catalog_fails_closed(setup, monkeypatch):
    client, calls = setup
    monkeypatch.setenv(mcp_write.CATALOG_ENV, json.dumps({'grants': [{**GRANT, 'endpoint': 'https://outside/mcp'}]}))
    assert client.get('/api/mcp/write/grants?project_id=personal').status_code == 503
    assert propose(client).status_code == 403
    assert not calls


def test_unknown_reconciliation_records_user_evidence_without_dispatch(setup,monkeypatch):
    client,calls=setup
    p=propose(client).json()
    url=BASE+'/'+p['id']+'/reconcile'
    body={'digest':p['digest'],'outcome':'not_applied','verification':'Independently inspected the target; file was unchanged.'}
    def reconcile(data=body,headers=ORIGIN,project='personal'):
        return client.post(url,params={'project_id':project},headers=headers,json=data)
    assert reconcile().status_code==409  # pending must never be reconciled
    async def uncertain(endpoint,token,method,params,**kwargs):
        calls.append((method,params))
        if method=='tools/list':return {'tools':[REMOTE]}
        return {'isError':True,'content':[{'type':'text','text':'Unsupported repository'}]}
    monkeypatch.setattr(mcp_transport,'rpc',uncertain)
    assert approval(client,p).json()['state']=='unknown'
    assert propose(client).status_code==409
    assert reconcile({**body,'digest':'0'*64}).status_code==409
    assert reconcile({**body,'verification':'bad'}).status_code==422
    assert reconcile(headers={}).status_code==403
    other=client.post('/api/projects',json={'name':'Other'}).json()['id']
    assert reconcile(project=other).status_code==404
    r=reconcile();assert r.status_code==200,r.text
    receipt=r.json();assert receipt['state']=='reconciled' and receipt['reconciliation_outcome']=='not_applied'
    assert receipt['reconciliation_text']==body['verification'] and receipt['digest']==p['digest']
    assert reconcile().status_code==409 and approval(client,p).status_code==409
    q=propose(client).json();assert q['state']=='pending' and q['digest']!=p['digest']
    assert len(writes(calls))==1
