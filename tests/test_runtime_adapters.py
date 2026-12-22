"""Independent adapter contract and denial tests; no real network or runner."""
import asyncio

import httpx
import pytest

import agent_ledger
import runtime_adapters as adapters
import runtime_adapter_policy as policy
import runtime_catalog
import runtime_permissions


def request(**kwargs):
    return adapters.DispatchRequest(**{'args':{},'project_id':'personal','frozen_repos':(),**kwargs})


def forbidden(*args,**kwargs):
    pytest.fail("Unexpected I/O or event")


def dispatch(name, req, *, writer=forbidden, db=forbidden):
    return asyncio.run(adapters.dispatch(name,req,writer=writer,db=db))


def test_server_catalog_dispatch_and_permission_policies_agree():
    assert adapters.supported_adapter_names()==policy.supported_adapter_names()
    for declaration in runtime_catalog.BUILTINS:
        spec=policy.policy(declaration.adapter)
        assert spec.builtin_grant==declaration.grant
        assert spec.frozen_scope==declaration.frozen_scope
    with pytest.raises(TypeError):
        policy.BUILTIN_ADAPTERS['mcp']='network'
    assert policy.policy('mcp_read').frozen_scope=='mcp_scope'
    decision=runtime_permissions.decide('mcp_untrusted',offered_names=['mcp_untrusted'],
        frozen_grants=['mcp'],live_grants=['mcp'],
        declaration=runtime_catalog.Capability('mcp_untrusted','mcp',None,'mcp_read',{}))
    assert decision.reason=='adapter_grant_mismatch' and not decision.allowed


@pytest.mark.parametrize('bad',['remote','unknown',None,[]])
def test_unknown_adapter_never_dispatches(bad):
    with pytest.raises(ValueError,match='No registered'):
        dispatch(bad,request())


def test_web_receipt_success_and_unavailable(monkeypatch):
    events=[];calls=[]
    async def search(url, query):
        calls.append((url,query))
        return [{'text':'Observed source'}]
    monkeypatch.setattr(adapters.research_chat,'search',search)
    r=dispatch('search',request(args={'query':'Orlando'}),writer=events.append)
    assert r=={'kind':'search','sources':[{'text':'Observed source'}],'warnings':[]}
    assert calls==[(adapters.research_chat.SEARCH_URL,'Orlando')]
    assert events==[{'type':'workflow','step':'Searching the web'}]
    async def unavailable(*args):
        raise adapters.SearchUnavailable('unavailable')
    monkeypatch.setattr(adapters.research_chat,'search',unavailable)
    assert dispatch('search',request(args={'query':'Orlando'}),writer=events.append)=={
        'kind':'search','sources':[],'warnings':['unavailable']}


@pytest.mark.parametrize('rows', [[], [{'url':'http://127.0.0.1','content':'private'}],
                                 [{'url':'https://example.org','content':'   '}]])
def test_web_http_200_without_usable_excerpt_warns(monkeypatch, rows):
    from web_research import search as real_search

    async def search(endpoint, query):
        def handler(req):
            if req.url.path=='/config':
                return httpx.Response(200,json={'engines':[{'name':'fixture','categories':['general'],'enabled':True}]})
            assert req.url.params['q']=='forecasting'
            assert req.url.params['format']=='json'
            return httpx.Response(200,json={'results':rows})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await real_search(endpoint,query,client)

    monkeypatch.setattr(adapters.research_chat,'SEARCH_URL','http://127.0.0.1:8087')
    monkeypatch.setattr(adapters.research_chat,'search',search)
    receipt=dispatch('search',request(args={'query':'forecasting'}),writer=lambda _:None)
    assert receipt['warnings']==['Web search returned no usable results.']
    assert not any(item['text'].strip() for item in receipt['sources'])


@pytest.mark.parametrize('granted',[True,False])
def test_github_live_grant_and_frozen_scope(monkeypatch,granted):
    events=[];calls=[]
    class Connection:
        closed=False
        def close(self): self.closed=True
    c=Connection()
    def project(connection,project_id):
        assert connection is c and project_id=='personal'
        return {'id':project_id,'settings':{'plugins':['github'] if granted else []}}
    async def execute(args,project_id,scope):
        assert c.closed
        calls.append((args,project_id,scope))
        return {'repositories':scope}
    monkeypatch.setattr(adapters.workspace_store,'project',project)
    monkeypatch.setattr(adapters.github_tools,'execute',execute)
    args={'operation':'repositories'}
    receipt=dispatch('github_read',request(args=args,frozen_repos=('owner/repo',)),writer=events.append,db=lambda:c)
    assert c.closed and receipt['kind']=='github'
    if granted:
        assert calls==[(args,'personal',['owner/repo'])]
        assert receipt['result']=={'repositories':['owner/repo']}
    else:
        assert not calls and 'revoked' in receipt['result']['error']


def test_python_preserves_inputs_and_provenance(monkeypatch):
    calls=[];events=[]
    async def run(code,files):
        calls.append((code,files))
        return {'stdout':'7','artifacts':[]}
    monkeypatch.setattr(adapters.python_tools,'run',run)
    args={'sku':'A'};provenance={'key':'inventory@1','digest':'test','arguments':args}
    inputs=({'name':'plugin-arguments.json','data':b'{}'},)
    result=dispatch('isolated_python',request(args=args,code='print(7)',inputs=inputs,provenance=provenance),writer=events.append)
    assert calls==[('print(7)',list(inputs))]
    assert result=={'kind':'python','result':{'stdout':'7','artifacts':[],'plugin':provenance}}
    assert events[-1]=={'type':'tool_start','code':'print(7)','plugin':provenance}


def test_ambiguous_python_outcome_is_not_retried(monkeypatch):
    calls=[]
    async def run(code,files):
        calls.append(code)
        raise httpx.ReadTimeout('private transport detail')
    monkeypatch.setattr(adapters.python_tools,'run',run)
    with pytest.raises(agent_ledger.UnknownToolOutcome,match='not be retried automatically'):
        dispatch('isolated_python',request(code='print(1)'),writer=lambda event:None)
    assert calls==['print(1)']


@pytest.mark.parametrize('adapter,receipt',[
    ('search',{'kind':'github','result':{}}),
    ('search',{'kind':'search','sources':[]}),
    ('github_read',{'kind':'github','result':None}),
    ('isolated_python',{'kind':'python','result':{}}),
    ('mcp_read',{'kind':'mcp','result':{}}),
])
def test_malformed_or_wrong_kind_receipts_fail_closed(adapter,receipt):
    with pytest.raises(agent_ledger.UnknownToolOutcome):
        adapters.validate_receipt(adapter,receipt)
