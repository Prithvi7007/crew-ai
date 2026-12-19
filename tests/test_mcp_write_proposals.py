"""Model calls can prepare a pending record, never authorize source mutation."""
import json
from contextlib import closing
import pytest
import app as a
import mcp_write
import model_backend
import runtime_catalog
import runtime_authorization
import workspace_api
from test_mcp_write import setup, GRANT, ARGS, TOKEN, writes, approval
from test_research_api import research_client

def test_model_proposal_only_exact_human_approval(setup, monkeypatch):
    client,calls=setup
    name=mcp_write.proposal_alias(mcp_write.proposal_snapshot('personal')[0])
    client.patch('/api/projects/personal',json={'settings':{'plugins':[],'memory_mode':'off'}})
    async def stream(ollama,req,messages,**kwargs):
        names=[s['function']['name'] for s in kwargs.get('tools') or []]
        if any(m.get('role')=='tool' for m in messages):
            assert not writes(calls)
            result=json.loads(next(m['content'] for m in reversed(messages) if m.get('role')=='tool'))
            assert result['state']=='pending'
            assert 'No write executed' in result['message']
            text='Proposal prepared. Review it in Plugins.'
            yield {'type':'delta','content':text}
            yield {'type':'model_result','text':text,'tool_calls':[],'metrics':{},'done_reason':'stop'}
            return
        assert name in names and GRANT['tool_name'] not in names
        assert not any('approve' in n for n in names)
        yield {'type':'model_result','text':'','tool_calls':[{'function':{'name':name,'arguments':ARGS}}],'metrics':{},'done_reason':'stop'}
    monkeypatch.setattr(model_backend,'stream_turn',stream)
    r=client.post('/api/chat',json={'model':'test','content':'Prepare the requested scoped file edit','tool_mode':'auto','context':8192})
    assert r.status_code==200,r.text
    ev=[json.loads(line) for line in r.text.splitlines()]
    assert ev[-1]['type']=='done',ev
    p,=client.get('/api/mcp/write/proposals?project_id=personal').json()
    assert p['arguments']==ARGS and p['state']=='pending'
    assert not writes(calls) and TOKEN not in r.text
    other=client.post('/api/projects',json={'name':'Other'}).json()['id']
    assert client.get('/api/mcp/write/proposals?project_id='+other).json()==[]
    assert approval(client,p,project=other).status_code==404
    assert approval(client,p).json()['state']=='acknowledged'
    assert len(writes(calls))==1
    assert approval(client,p).status_code==409

@pytest.mark.parametrize('mode,content,offered',[('auto','Prepare a change',True),('manual','Prepare a change',False),('off','Prepare a change',False),('auto','Do not write anything',False),('auto','Do not use MCP tools',False)])
def test_model_proposal_grant_freeze(setup,mode,content,offered):
    client,_=setup
    req=a.Chat(model='test',content=content,tool_mode=mode,context=8192)
    with closing(a.db()) as c:plan=workspace_api.freeze(c,req)
    schemas=runtime_catalog.schemas(req,plan)
    assert any(s['function']['name'].startswith('propose_write_') for s in schemas)==offered
    assert not any(g.startswith(mcp_write.PROPOSAL_PREFIX) for g in client.get('/api/projects').json()[0]['settings']['plugins'])

def test_frozen_proposal_rechecks_revision_and_project(setup,monkeypatch):
    client,_=setup
    req=a.Chat(model='test',content='Prepare a change',tool_mode='auto',context=8192)
    with closing(a.db()) as c:
        plan=workspace_api.freeze(c,req)
        t,=plan['write_proposals']
        name=mcp_write.proposal_alias(t)
        declaration=runtime_catalog.declaration(name,write_proposals=[t])
        def decide(pid):
            return runtime_authorization.current_decision(c,name=name,project_id=pid,plan=plan,offered_names=[name],declaration=declaration)
        assert decide('personal').allowed
        monkeypatch.setenv(GRANT['token_env'],'different-token-'+'z'*32)
        assert not decide('personal').allowed

def test_uncertain_write_blocks_different_pending_for_same_grant(setup,monkeypatch):
    from test_mcp_write import propose, REMOTE
    import mcp_transport
    client,calls=setup
    first=propose(client).json()
    second=propose(client,{**ARGS,'content':'alternate edit'}).json()
    async def unknown(endpoint,token,method,params,**kwargs):
        calls.append((method,params))
        if method=='tools/list':return {'tools':[REMOTE]}
        raise mcp_transport.McpTransportError('lost acknowledgement')
    monkeypatch.setattr(mcp_transport,'rpc',unknown)
    assert approval(client,first).json()['state']=='unknown'
    assert approval(client,second).status_code==409
    assert propose(client,{**ARGS,'content':'third edit'}).status_code==409
    assert len(writes(calls))==1
