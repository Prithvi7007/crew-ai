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


def test_explicit_mcp_write_proposal_has_truthful_native_guidance(setup, monkeypatch):
    """Reproduce the real acceptance setup: proposal grant, no read grants, explicit MCP."""
    client,calls=setup
    name=mcp_write.proposal_alias(mcp_write.proposal_snapshot('personal')[0])
    assert client.patch('/api/projects/personal',json={'settings':{'plugins':[],'memory_mode':'off'}}).status_code==200
    seen=[]
    async def stream(ollama,req,messages,**kwargs):
        names=[s['function']['name'] for s in kwargs.get('tools') or []]
        if any(m['role']=='tool' for m in messages):
            text='Pending proposal; review exact arguments in Plugins.'
            yield {'type':'delta','content':text}
            yield {'type':'model_result','text':text,'tool_calls':[],'metrics':{},'done_reason':'stop'}
            return
        assert name in names
        guidance='\n'.join(m['content'] for m in messages if m['role']=='system')
        seen.append(guidance)
        # A deterministic model that follows the misleading availability message
        # declines the action; matching the exact live acceptance symptom.
        if 'No native MCP functions are offered this turn' in guidance:
            text='There is no available native MCP function.'
            yield {'type':'delta','content':text}
            yield {'type':'model_result','text':text,'tool_calls':[],'metrics':{},'done_reason':'stop'}
        else:
            yield {'type':'model_result','text':'','tool_calls':[{'function':{'name':name,'arguments':ARGS}}],'metrics':{},'done_reason':'stop'}
    monkeypatch.setattr(model_backend,'stream_turn',stream)
    r=client.post('/api/chat',json={'model':'test','content':'Use the MCP write proposal preparation tool '+name+' with the exact JSON arguments '+json.dumps(ARGS)+'. Prepare the pending proposal for human review.',
                                   'tool_mode':'auto','execution_engine':'graph','project_id':'personal','context':8192})
    assert r.status_code==200 and json.loads(r.text.splitlines()[-1])['type']=='done'
    proposals=client.get('/api/mcp/write/proposals?project_id=personal').json()
    assert len(proposals)==1 and proposals[0]['arguments']==ARGS and proposals[0]['state']=='pending'
    assert seen and all('No native MCP functions are offered this turn' not in x for x in seen)
    assert not writes(calls)


def test_explicit_proposal_skipped_by_model_replans_without_false_success(setup, monkeypatch):
    client,calls=setup
    name=mcp_write.proposal_alias(mcp_write.proposal_snapshot('personal')[0])
    client.patch('/api/projects/personal',json={'settings':{'plugins':[],'memory_mode':'off'}})
    attempts=[]
    async def stream(ollama,req,messages,**kwargs):
        attempts.append(messages)
        if any(m['role']=='tool' for m in messages):
            text='Pending proposal; review exact arguments in Plugins.'
            yield {'type':'delta','content':text}
            yield {'type':'model_result','text':text,'tool_calls':[],'metrics':{},'done_reason':'stop'}
        elif len(attempts)==1:
            text='I prepared the proposal.'
            yield {'type':'delta','content':text}
            yield {'type':'model_result','text':text,'tool_calls':[],'metrics':{},'done_reason':'stop'}
        else:
            assert any('pending proposal' in m['content'].lower() and 'controller' in m['content'].lower() for m in messages if m['role']=='user')
            yield {'type':'model_result','text':'','tool_calls':[{'function':{'name':name,'arguments':ARGS}}],'metrics':{},'done_reason':'stop'}
    monkeypatch.setattr(model_backend,'stream_turn',stream)
    r=client.post('/api/chat',json={'model':'test','content':'Prepare an MCP write proposal for this exact edit: '+json.dumps(ARGS),
                                  'tool_mode':'auto','execution_engine':'graph','project_id':'personal','context':8192})
    events=[json.loads(line) for line in r.text.splitlines()]
    assert r.status_code==200 and events[-1]['type']=='done'
    proposals=client.get('/api/mcp/write/proposals?project_id=personal').json()
    assert len(proposals)==1 and proposals[0]['arguments']==ARGS and proposals[0]['state']=='pending'
    assert not any('I prepared the proposal.' in e.get('content','') for e in events if e.get('type')=='delta')
    msg=client.get('/api/conversations/'+events[-1]['conversation_id']).json()['messages'][-1]
    assert msg['evidence']['write_proposals'][0]['state']=='pending'
    assert not writes(calls)


@pytest.mark.parametrize('prompt',['Do not prepare a write proposal','Do not prepare a pending MCP write proposal','How do I prepare an MCP write proposal?','I just want to discuss an MCP write proposal'])
def test_proposal_obligation_never_forces_negative_or_information_request(setup,prompt):
    client,_=setup
    req=a.Chat(model='test',content=prompt,tool_mode='auto',context=8192)
    with closing(a.db()) as c:plan=workspace_api.freeze(c,req)
    assert not plan['routing'].get('write_proposal_requested')
    if prompt.startswith('Do not'):
        assert not plan['write_proposals']


@pytest.mark.parametrize('grant_available',[True,False])
def test_explicit_proposal_failure_is_truthful_and_never_writes(setup,monkeypatch,grant_available):
    client,calls=setup
    client.patch('/api/projects/personal',json={'settings':{'plugins':[],'memory_mode':'off'}})
    if not grant_available:monkeypatch.delenv(mcp_write.CATALOG_ENV)
    attempts=[]
    async def stream(ollama,req,messages,**kwargs):
        attempts.append(1)
        text='I wrote the source file.'
        yield {'type':'delta','content':text}
        yield {'type':'model_result','text':text,'tool_calls':[],'metrics':{},'done_reason':'stop'}
    monkeypatch.setattr(model_backend,'stream_turn',stream)
    r=client.post('/api/chat',json={'model':'test','content':'Prepare an MCP write proposal for this exact edit: '+json.dumps(ARGS),'tool_mode':'auto','execution_engine':'graph','project_id':'personal','context':8192})
    events=[json.loads(line) for line in r.text.splitlines()]
    assert r.status_code==200 and events[-1]['type']=='done'
    assert len(attempts)==(2 if grant_available else 1)
    assert not any('I wrote the source file.' in e.get('content','') for e in events if e.get('type')=='delta')
    msg=client.get('/api/conversations/'+events[-1]['conversation_id']).json()['messages'][-1]
    assert msg['evidence']['write_proposal_execution']=={'status':'unprepared','pending':0}
    assert 'No pending write proposal was recorded' in msg['content']
    assert client.get('/api/mcp/write/proposals?project_id=personal').json()==[] and not writes(calls)


def test_model_wrong_fixed_argument_never_silently_corrected(setup,monkeypatch):
    client,calls=setup
    name=mcp_write.proposal_alias(mcp_write.proposal_snapshot('personal')[0])
    client.patch('/api/projects/personal',json={'settings':{'plugins':[],'memory_mode':'off'}})
    attempts=[]
    async def stream(ollama,req,messages,**kwargs):
        attempts.append(1)
        if len(attempts)==1:
            yield {'type':'model_result','text':'','tool_calls':[{'function':{'name':name,'arguments':{**ARGS,'path':'docs/unauthorized.md'}}}],'metrics':{},'done_reason':'stop'}
        else:
            errors=[json.loads(m['content']) for m in messages if m['role']=='tool']
            assert errors and errors[0].get('error')
            text='Required scope mismatches; cannot prepare.'
            yield {'type':'delta','content':text}
            yield {'type':'model_result','text':text,'tool_calls':[],'metrics':{},'done_reason':'stop'}
    monkeypatch.setattr(model_backend,'stream_turn',stream)
    r=client.post('/api/chat',json={'model':'test','content':'Prepare an MCP write proposal for this exact edit: '+json.dumps(ARGS),'tool_mode':'auto','execution_engine':'graph','context':8192})
    events=[json.loads(line) for line in r.text.splitlines()]
    assert r.status_code==200 and events[-1]['type']=='done'
    assert client.get('/api/mcp/write/proposals?project_id=personal').json()==[]
    assert not writes(calls) and not calls
