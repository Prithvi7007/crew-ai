"""Multi-step MCP recovery at the actual V2 dispatch/ledger boundary."""
import asyncio
import json
import sqlite3
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

pytest.importorskip('mcp')
pytest.importorskip('langgraph')
import agent_ledger
import memory_store
import workspace_store
from engine_v2 import approval_store, connectors, registry, runtime, workflow
from engine_v2.catalog import normalize_catalog


def proposal(rows, *, answers=(), servers=(), read_only=False, wait_for_jobs=True):
    """Rows are (id, verbatim span, goal, alias, args, dependencies)."""
    return {'objectives':[dict(zip(('id','source','goal','alias','arguments','depends_on'),row)) for row in rows],
        'answer_requirements':list(answers),'scope':{'servers':list(servers),'read_only':read_only,'wait_for_jobs':wait_for_jobs}}


@pytest.fixture
def setup(tmp_path, monkeypatch):
    def db():
        connection=sqlite3.connect(tmp_path/'workflow.db')
        connection.row_factory=sqlite3.Row
        connection.execute('PRAGMA foreign_keys=ON')
        return connection
    snapshot=registry.ConnectorCatalog('direct-fixture','connection',normalize_catalog('direct-fixture',[
        {'name':'structure','inputSchema':{'type':'object'},'annotations':{'readOnlyHint':True}},
        {'name':'document','inputSchema':{'type':'object'},'annotations':{'readOnlyHint':True}},
        {'name':'job_status','inputSchema':{'type':'object','properties':{'job_id':{'type':'string'}},'required':['job_id']},'annotations':{'readOnlyHint':True}},
        {'name':'resource_status','inputSchema':{'type':'object','properties':{'resource_id':{'type':'string'}},'required':['resource_id'],'additionalProperties':False},'annotations':{'readOnlyHint':True}},
        # A misleading read-like name is not independent read-only verification.
        {'name':'read_detail','inputSchema':{'type':'object'}},
    ]))
    with closing(db()) as c,c:
        c.executescript('CREATE TABLE conversations(id TEXT PRIMARY KEY); CREATE TABLE messages(id INTEGER PRIMARY KEY);')
        workspace_store.schema(c)
        memory_store.schema(c)
        runtime.init_schema(c)
        agent_ledger.schema(c)
        c.execute("""INSERT INTO analysis_runs(id,request_key,fingerprint,project_id,request_json,plan_json,state,created,updated)
                     VALUES ('run','run','finger','personal','{}','{}','running',1,1)""")
        offered={}
        aliases={}
        for tool in snapshot.catalog.tools:
            grant=registry.review_tool(c,[snapshot],project_id='personal',server_id=tool.server_id,
                tool_name=tool.name,schema_digest=tool.schema_digest,connection_revision='connection',expected_risk=tool.risk)
            aliases[tool.name]=tool.alias
            offered[tool.alias]={'server_id':tool.server_id,'tool_name':tool.name,'schema_digest':tool.schema_digest,
                'grant_revision':grant.review.revision,'connector_revision':'connection'}
    manager=SimpleNamespace(snapshots=[snapshot],validate_arguments=lambda *args:None,
        prepare_invoke=AsyncMock(),invoke=AsyncMock())
    port=runtime.Ports.__new__(runtime.Ports)
    port.b={'db':db};port.req=SimpleNamespace(tool_mode='auto',file_ids=[]);port.plan={}
    port.run_id='run';port.manager=manager;port.project='personal';port.worker_token=None # Direct pre-canonical fixture; fenced dispatch tested separately.
    events=[]
    monkeypatch.setattr(runtime,'get_stream_writer',lambda:events.append)
    monkeypatch.setattr(runtime,'validate_files',lambda *args:None)
    state={'offered':offered,'memory_revision':0,'evidence':{'sources':[],'warnings':[],'mcp':[],
        'tool_receipts':[],'external_attempts':[],'python':[]}}
    def pending(operation, name):
        return {'operation_id':operation,'call':{'id':operation,'function':{'name':aliases[name],'arguments':{}}}}
    return db,manager,port,state,pending,events


def test_worker_fence_prevents_obsolete_provider_dispatch(setup):
    from run_scheduler import bind_claim, ClaimLost
    db,manager,port,state,pending,events=setup
    with closing(db()) as c,c:
        c.execute('CREATE TABLE bai_run_claims(run_id TEXT PRIMARY KEY,token TEXT NOT NULL)')
        bind_claim(c,'run','replacement')
    port.worker_token='obsolete'
    with pytest.raises(ClaimLost):
        asyncio.run(port.dispatch(state,pending('1','structure')))
    manager.prepare_invoke.assert_not_awaited()
    manager.invoke.assert_not_awaited()
    with closing(db()) as c:
        assert c.execute("SELECT COUNT(*) FROM tool_operations WHERE run_id='run'").fetchone()[0]==0


def test_read_failure_preserves_prior_result_and_replays_only_local_diagnostic(setup):
    db,manager,port,state,pending,events=setup
    manager.invoke.side_effect=[{'content':[{'type':'text','text':'actual structure'}],
        'structuredContent':None,'isError':False},connectors.ConnectorUnavailable('PRIVATE raw failure')]
    first=asyncio.run(port.dispatch(state,pending('1','structure')))
    state['evidence']=first['evidence']
    assert first['evidence']['sources'][0]['label']=='M1'
    failed=asyncio.run(port.dispatch(state,pending('2','document')))
    error=json.loads(failed['message']['content'])
    assert failed['message']['tool_call_id']=='2'
    assert error['acknowledged'] is False and error['failed'] is True
    assert 'PRIVATE' not in json.dumps(failed)
    evidence=failed['evidence']
    assert [item['label'] for item in evidence['sources']]==['M1']
    assert len(evidence['mcp'])==1  # the failed read did not get a fabricated provider result
    assert evidence['external_attempts'][-1]['status']=='unacknowledged'
    assert evidence['tool_receipts'][-1]['status']=='unacknowledged'
    assert 'label' not in evidence['tool_receipts'][-1]
    assert 'actual structure' in evidence['sources'][0]['text']
    with closing(db()) as c:
        assert c.execute("SELECT state FROM tool_operations WHERE operation='2'").fetchone()[0]=='read_failed'
        assert not agent_ledger.unknown(c,'run')
    replayed=asyncio.run(port.dispatch(state,pending('2','document')))
    assert replayed==failed
    assert manager.invoke.await_count==2
    answer=runtime.ground_answer('The available structure is here [M1].',evidence)
    assert 'unacknowledged' in answer.lower() and '[M1]' in answer
    assert evidence['verification']['source_labels']==['M1']


def test_unannotated_read_like_name_requires_approval_and_unknown_is_not_replayed(setup):
    db,manager,port,state,pending,events=setup
    call=pending('1','read_detail')
    waiting=asyncio.run(port.dispatch(state,call))
    manager.invoke.assert_not_awaited()
    with closing(db()) as c,c:
        approval_store.decide(c,'run','personal','1',waiting['waiting']['digest'],True)
    manager.invoke.side_effect=connectors.ConnectorUnavailable('PRIVATE raw failure')
    with pytest.raises(agent_ledger.UnknownToolOutcome,match='did not acknowledge'):
        asyncio.run(port.dispatch(state,call))
    with closing(db()) as c:
        assert agent_ledger.unknown(c,'run')
        assert approval_store.get(c,'run','personal','1')['state']=='in_flight'
    with pytest.raises(agent_ledger.UnknownToolOutcome):
        asyncio.run(port.dispatch(state,call))
    assert manager.invoke.await_count==1


def test_graph_continues_model_after_unacknowledged_reviewed_read(setup):
    from langgraph.checkpoint.memory import InMemorySaver
    db,manager,port,state,pending,events=setup
    manager.invoke.side_effect=[{'content':[{'type':'text','text':'first returned result'}],
        'structuredContent':None,'isError':False},connectors.ConnectorUnavailable('private failure')]
    finalized=[]
    async def prepare():
        return {**state,'messages':[{'role':'user','content':'Find both documents'}], 'generation':0}
    async def model(current):
        if current['generation']==0:
            return {'pending':[pending('one','structure'),pending('two','document')],'generation':1}
        assert len(current['messages'])==3
        assert json.loads(current['messages'][1]['content'])['label']=='M1'
        assert json.loads(current['messages'][2]['content'])['acknowledged'] is False
        return {'answer':'The first document was returned [M1].','pending':[],'generation':2}
    async def finalize(current):
        finalized.append(runtime.ground_answer(current['answer'],current['evidence']))
    async def assess(current):return {}  # this fixture isolates receipt replay
    port.prepare=prepare;port.model=model;port.assess=assess;port.finalize=finalize
    graph=workflow.build(port,InMemorySaver())
    result=asyncio.run(graph.ainvoke({}, {'configurable':{'thread_id':'fixture'}}, durability='sync'))
    assert result['generation']==2 and manager.invoke.await_count==2
    assert result['evidence']['sources'][0]['label']=='M1'
    assert len(finalized)==1 and 'unacknowledged' in finalized[0]


def test_identical_reviewed_read_is_reused_not_dispatched_or_recited(setup):
    db,manager,port,state,pending,events=setup
    manager.invoke.return_value={'content':[{'type':'text','text':'actual structure'}],
                                 'structuredContent':None,'isError':False}
    first=asyncio.run(port.dispatch(state,pending('v2-1-0','structure')))
    state['evidence']=first['evidence']
    repeated=asyncio.run(port.dispatch(state,pending('v2-2-0','structure')))
    assert manager.invoke.await_count==1
    assert [s['label'] for s in repeated['evidence']['sources']]==['M1']
    assert json.loads(repeated['message']['content'])['label']=='M1'
    assert repeated['evidence']['tool_receipts'][-1]['status']=='reused'
    with closing(db()) as c:
        assert c.execute('SELECT COUNT(*) FROM tool_operations').fetchone()[0]==1


def test_identical_failed_reviewed_read_is_not_replayed(setup):
    db,manager,port,state,pending,events=setup
    manager.invoke.side_effect=connectors.ConnectorUnavailable('timeout')
    first=asyncio.run(port.dispatch(state,pending('v2-1-0','structure')))
    state['evidence']=first['evidence']
    repeated=asyncio.run(port.dispatch(state,pending('v2-2-0','structure')))
    assert manager.invoke.await_count==1
    assert not repeated['evidence']['sources']
    assert json.loads(repeated['message']['content'])['status']=='duplicate_read_failed'

def test_identical_result_for_distinct_read_arguments_keeps_exact_receipt_origin(setup):
    db,manager,port,state,pending,events=setup
    manager.invoke.return_value={'structuredContent':{'value':'same'},'content':[]}
    async def run():
        for op,resource in (('first','a'),('second','b'),('third','b')):
            call=pending(op,'resource_status')
            call['call']['function']['arguments']={'resource_id':resource}
            result=await port.dispatch(state,call)
            state['evidence']=result['evidence']
        reused=state['evidence']['tool_receipts'][-1]
        assert reused['status']=='reused' and reused['source_operation_id']=='second'
        assert reused['result']['label']=='M2'
    asyncio.run(run())
    assert manager.invoke.await_count==2

def test_cache_hit_restores_original_receipt_identity_when_checkpoint_lacks_evidence(setup):
    db,manager,port,state,pending,events=setup
    manager.invoke.return_value={'structuredContent':{'value':'actual'},'content':[]}
    async def run():
        await port.dispatch(state,pending('first','structure'))  # durable ledger, no checkpoint evidence
        result=await port.dispatch(state,pending('second','structure'))
        receipts=result['evidence']['tool_receipts']
        assert [r['operation_id'] for r in receipts]==['first','second']
        assert [r['status'] for r in receipts]==['returned','reused']
        assert receipts[-1]['source_operation_id']=='first'
        assert receipts[0]['schema_digest'] and receipts[0]['connector_revision'] and receipts[0]['grant_revision']
        assert len(result['evidence']['sources'])==1
    asyncio.run(run())
    assert manager.invoke.await_count==1


def test_tool_loop_continues_beyond_prior_ceiling_and_stops_on_repeated_state():
    state={'generation':0,'messages':[],'evidence':{'sources':[],'tool_receipts':[],'python':[]}}
    first=runtime.retrieval_progress(state)
    state['execution_observations']=first['execution_observations']
    for i in range(80):
        state['generation']+=1
        state['messages'].append({'role':'assistant','tool_calls':[{'id':str(i),
            'function':{'name':'read','arguments':{'index':i}}}]})
        state['evidence']['sources'].append({'label':'M'+str(i), 'kind':'mcp','text':'row '+str(i)})
        step=runtime.retrieval_progress(state)
        assert not step['stop']
        state['execution_observations']=step['execution_observations']
    state['generation']+=1
    state['messages'].append({'role':'assistant','tool_calls':[{'id':'new-id',
        'function':{'name':'read','arguments':'{"index":79}'}}]})
    state['evidence']['sources'].append({'label':'M999','kind':'mcp','text':'row 79'})
    assert runtime.retrieval_progress(state)['reason']=='no_new_execution_state'


def test_context_overflow_finalizes_with_real_evidence(setup):
    db,manager,port,state,pending,events=setup
    port.capacity=100;port.req.content='request';port.current_builtins=lambda c:[]
    state.update(generation=0,messages=[{'role':'user','content':'X'*1000}])
    state['evidence']['sources']=[{'kind':'mcp','label':'M1','name':'read','text':'actual result'}]
    result=asyncio.run(port.model(state))
    assert result['done_reason']=='context_capacity' and not result['pending']
    assert result['evidence']['sources']==state['evidence']['sources']
    assert result['answer']=='Synthesize the returned evidence.'


def test_provider_failure_is_visible_alongside_successful_source():
    evidence={'sources':[{'kind':'mcp','label':'M1','name':'read','text':'actual structure'}],
              'external_attempts':[{'status':'returned','label':'M1','tool':'read'},
                                   {'status':'error','tool':'fetch'}]}
    answer=runtime.ground_answer('Structure [M1].',evidence)
    assert 'Structure [M1]' in answer and 'failed' in answer.lower()


def test_distinct_read_arguments_are_never_deduplicated(setup):
    db,manager,port,state,pending,events=setup
    manager.invoke.return_value={'content':[{'type':'text','text':'actual structure'}],
                                 'structuredContent':None,'isError':False}
    first=asyncio.run(port.dispatch(state,pending('one','structure')))
    state['evidence']=first['evidence']
    other=pending('two','structure')
    other['call']['function']['arguments']={'query':'different'}
    result=asyncio.run(port.dispatch(state,other))
    assert manager.invoke.await_count==2
    assert len(result['evidence']['sources'])==2


def test_approved_operations_are_never_deduplicated(setup):
    db,manager,port,state,pending,events=setup
    manager.invoke.return_value={'content':[{'type':'text','text':'actual approved result'}],
                                 'structuredContent':None,'isError':False}
    first=pending('one','read_detail')
    waiting=asyncio.run(port.dispatch(state,first))
    with closing(db()) as c,c:
        approval_store.decide(c,'run','personal','one',waiting['waiting']['digest'],True)
    result=asyncio.run(port.dispatch(state,first))
    state['evidence']=result['evidence']
    second=asyncio.run(port.dispatch(state,pending('two','read_detail')))
    assert second.get('waiting')
    assert manager.invoke.await_count==1


@pytest.mark.parametrize('outcome',['new','same','review_failure','validation_repair'])
def test_useful_synthesis_routes_material_read_or_retains_checked_partial(setup,monkeypatch,outcome):
    from langgraph.checkpoint.memory import InMemorySaver
    import answer_grounding as grounding
    db,manager,port,state,pending,events=setup
    port.b['OLLAMA']='fixture'
    port.req.content='Find both actual documents.'
    port.req.context=8192;port.req.output_tokens=512
    port.current_builtins=lambda c:[]
    # Real reviewed reads remain exposed; an unannotated mutation does not.
    with closing(db()) as c:
        before=port.view(c);_,readonly=port.coverage_tools([],before)
        assert len(readonly.tools)<len(before.tools)
        assert all(t.grant.risk=='read' for t in readonly.tools)
        memory={'mode':workspace_store.project(c,'personal')['settings']['memory_mode'],'used':[],'episodes':[]}
    manager.invoke.side_effect=[
        {'content':[{'type':'text','text':'actual structure'}],'isError':False},
        {'content':[{'type':'text','text':'actual detail'}],'isError':False},
    ]
    def section(text,label):
        return {'text':text,'sources':[label]}
    first={'sections':[section('actual structure','M1'),
        section('The returned structure does not include the requested details.','M1')],
        'next_read':'Retrieve actual details'}
    second={'sections':[section('actual structure','M1'),section('actual detail','M2')],
        'next_read':''}
    more_evidence=outcome!='same'
    if outcome=='review_failure':
        replies=[(first,{}),runtime.model_backend.ModelFailure('fixture','review',0)]
    elif outcome=='validation_repair':
        invalid={'sections':[section('invented version 9.8.7','M1')],'next_read':''}
        replies=[(invalid,{}),(first,{}),(second,{})]
    else:replies=[(first,{}),(second,{})]
    reviewer=AsyncMock(side_effect=replies)
    monkeypatch.setattr(runtime.model_backend,'complete_json',reviewer)
    finalized=[]
    async def prepare():
        return {**state,'messages':[{'role':'user','content':port.req.content}],
                'generation':0,'metrics':{'eval_count':0},'evidence':{**state['evidence'],'memory':memory}}
    async def model(current):
        if current['generation']==0:return {'generation':1,'pending':[pending('one','structure')]}
        if current['generation']==1:return {'generation':2,'pending':[],'answer':'draft structure'}
        if current['generation']==2:
            assert current['assessment']['continue']
            return {'generation':3,'pending':[pending('two','document')] if more_evidence else [],
                    'answer':'draft'}
        return {'generation':4,'pending':[],'answer':'draft all'}
    async def finalize(current):finalized.append(current)
    port.prepare=prepare;port.model=model;port.finalize=finalize
    result=asyncio.run(workflow.build(port,InMemorySaver()).ainvoke({},
        {'configurable':{'thread_id':'coverage-fixture'}},durability='sync'))
    assert len(finalized)==1
    assert reviewer.await_count==(3 if outcome=='validation_repair' else 2 if more_evidence else 1)
    assert manager.invoke.await_count==(2 if more_evidence else 1)
    complete=outcome in ('new','validation_repair')
    assert result['assessment']['complete'] is complete
    assert not result['assessment']['continue']
    assert 'actual structure [M1]' in finalized[0]['answer']
    assert grounding.verify_section_receipt(finalized[0]['answer'],result['evidence']['grounding_review'],result['evidence']['sources'])
    if complete:
        assert 'actual detail [M2]' in finalized[0]['answer']
    else:
        assert 'does not include the requested details' in finalized[0]['answer']
        assert 'Still unverified:' not in finalized[0]['answer']
        if outcome=='review_failure':
            assert result['assessment']['stop_reason']=='review_unavailable'
            assert result['evidence']['grounding_review']['unreconciled_sources']==['M2']
            assert 'earlier checked evidence' in finalized[0]['answer']
        else:assert result['assessment']['stop_reason']=='no_new_evidence'


def test_coverage_followup_model_never_offers_write_and_prompt_is_not_checkpointed(setup,monkeypatch):
    db,manager,port,state,pending,events=setup
    port.b['OLLAMA']='fixture';port.req.content='Find more evidence';port.req.context=8192
    port.req.output_tokens=512;port.capacity=24576;port.current_builtins=lambda c:[]
    state.update(generation=1,messages=[{'role':'user','content':port.req.content}],
                 metrics={'eval_count':0},assessment={'basis':'fixture','continue':True,'next_read':'more detail'})
    with closing(db()) as c:
        allowed={t.tool.alias for t in port.view(c).tools if t.grant.risk=='read'}
    async def stream(_endpoint,_req,messages,*,tools=None,**kw):
        assert {t['function']['name'] for t in tools}==allowed
        assert 'Potential evidence' in messages[0]['content']
        yield {'type':'model_result','text':'partial','tool_calls':[],'metrics':{},'done_reason':'stop'}
    monkeypatch.setattr(runtime.model_backend,'stream_turn',stream)
    result=asyncio.run(port.model(state))
    assert result['messages']==state['messages']
    assert result['answer']=='partial'


def test_failed_read_repair_model_preserves_prior_checked_answer(setup,monkeypatch):
    import answer_grounding as grounding
    db,manager,port,state,pending,events=setup
    port.b['OLLAMA']='fixture';port.req.content='Find more evidence';port.req.context=8192
    port.req.output_tokens=512;port.capacity=24576;port.current_builtins=lambda c:[]
    with closing(db()) as c:mode=workspace_store.project(c,'personal')['settings']['memory_mode']
    source={'kind':'mcp','label':'M1','name':'structure','text':'Actual structure'}
    review=grounding.checked_coverage_review({'requirements':[
        {'requirement':'Structure','status':'supported','text':'Actual structure','sources':['M1'],'gap':''},
        {'requirement':'Detail','status':'missing','text':'','sources':[],'gap':'new source'}]},grounding.evidence_packet([source]))
    state['evidence'].update(sources=[source],memory={'mode':mode,'used':[],'episodes':[]},
                              grounding_review={**review,'status':'partial_source_sections'})
    state.update(generation=1,messages=[{'role':'user','content':port.req.content}],
                 metrics={'eval_count':0},assessment={'basis':runtime.sufficiency.basis(state['evidence']),
                     'continue':True,'complete':False,'coverage':review['coverage'],'answer':review['answer']})
    async def fail(*args,**kwargs):
        if False:yield {}
        raise runtime.model_backend.ModelFailure('fixture','read-repair',0)
    monkeypatch.setattr(runtime.model_backend,'stream_turn',fail)
    reviewer=AsyncMock()
    monkeypatch.setattr(runtime.model_backend,'complete_json',reviewer)
    model=asyncio.run(port.model(state))
    assert not model['pending'] and model['done_reason']=='coverage_model_unavailable'
    result=asyncio.run(port.assess({**state,**model}))
    reviewer.assert_not_awaited()
    assert not result['assessment']['continue']
    assert result['assessment']['stop_reason']=='model_unavailable'
    assert 'Actual structure [M1]' in result['answer']
    assert 'earlier checked evidence' in result['answer']
    assert grounding.verify_section_receipt(result['answer'],result['evidence']['grounding_review'],[source])


def test_native_job_monitor_reads_fresh_status_without_replaying_write(setup,monkeypatch):
    db,manager,port,state,pending,events=setup
    port.req.content='Call read_detail and wait for terminal result.'
    state.update(messages=[],pending=[])
    call=pending('write','read_detail')
    waiting=asyncio.run(port.dispatch(state,call))
    with closing(db()) as c,c:
        approval_store.decide(c,'run','personal','write',waiting['waiting']['digest'],True)
    def result(status):
        return {'isError':False,'structuredContent':{'id':'job123','kind':'release','state':status},'content':[]}
    manager.invoke.side_effect=[result('queued'),result('running'),result('succeeded')]
    monkeypatch.setattr(runtime.asyncio,'sleep',AsyncMock())
    async def run():
        first=await port.dispatch(state,call)
        state['evidence']=first['evidence']
        state['messages'].append(first['message'])
        state.update(await port.followup(state,call,first))
        first_poll=state['pending'].pop()
        second=await port.dispatch(state,first_poll)
        state['evidence']=second['evidence']
        state['messages'].append(second['message'])
        state.update(await port.followup(state,first_poll,second))
        second_poll=state['pending'].pop()
        third=await port.dispatch(state,second_poll)
        state['evidence']=third['evidence']
        state.update(await port.followup(state,second_poll,third))
        assert not state['pending']
        assert first_poll['operation_id']!=second_poll['operation_id']
        assert runtime.operations.jobs(state['evidence'])[('direct-fixture','job123')]['state']=='succeeded'
    asyncio.run(run())
    assert manager.invoke.await_count==3
    assert [call.args[1] for call in manager.invoke.await_args_list]==['read_detail','job_status','job_status']


@pytest.mark.parametrize('decision,outcome',[(False,'rejected'),(True,'error'),(True,'job')])
def test_exact_user_native_operation_uses_actual_checkpoint_and_approval(setup,monkeypatch,decision,outcome):
    from langgraph.checkpoint.memory import InMemorySaver
    from langgraph.types import Command
    db,manager,port,state,pending,events=setup
    port.req.content='Invoke the native read_detail tool now with exactly these arguments: {}'
    def forbid_model(*args,**kwargs):
        raise AssertionError('Exact invocation must not use model tool selection')
    monkeypatch.setattr(runtime.model_backend,'stream_turn',forbid_model)
    monkeypatch.setattr(runtime.asyncio,'sleep',AsyncMock())
    if outcome=='job':
        job={'id':'job123','kind':'fixture','state':'queued'}
        manager.invoke.side_effect=[{'structuredContent':job},{'structuredContent':{**job,'state':'succeeded'}}]
    else:
        manager.invoke.return_value={'isError':True,'content':[{'type':'text','text':'Run the trusted project checks before publishing'}]}
    finalized=[]
    async def prepare():
        return {**state,'messages':[{'role':'user','content':port.req.content}],'generation':0,'job_monitors':{}}
    async def finalize(current):
        finalized.append(current['answer'])
    port.prepare=prepare;port.finalize=finalize
    async def run():
        saver=InMemorySaver();graph=workflow.build(port,saver);conf={'configurable':{'thread_id':'native'}}
        await graph.ainvoke({},conf,durability='sync')
        snap=await graph.aget_state(conf)
        assert snap.next==('approval',)
        manager.invoke.assert_not_awaited()
        with closing(db()) as c,c:
            row=approval_store.get(c,'run','personal','exact-1')
            assert row['arguments']=={} and row['tool_name']=='read_detail' and row['state']=='pending'
            approval_store.decide(c,'run','personal','exact-1',row['digest'],decision)
        result=await workflow.build(port,saver).ainvoke(Command(resume=True),conf,durability='sync')
        assert len(finalized)==1
        if outcome=='rejected':
            manager.invoke.assert_not_awaited()
            assert 'User rejected' in result['answer']
            assert result['evidence']['operation_verification']['state']=='denied'
            assert result['evidence']['operation_verification']['complete'] is False
        elif outcome=='error':
            assert manager.invoke.await_count==1
            assert 'trusted project checks' in result['answer']
            assert result['evidence']['operation_verification']['complete'] is False
            from engine_v2.api import approval_public
            with closing(db()) as c:
                public=approval_public(approval_store.get(c,'run','personal','exact-1'))
            assert public['state']=='completed' and public['execution_status']=='provider_error'
            assert 'trusted project checks' in public['provider_error']
        else:
            assert manager.invoke.await_count==2
            assert 'job123' in result['answer'] and '**succeeded**' in result['answer']
            assert result['evidence']['operation_verification']['complete'] is True
            assert [call.args[1] for call in manager.invoke.await_args_list]==['read_detail','job_status']
    asyncio.run(run())







def test_read_submitted_job_monitors_without_model_polling(setup,monkeypatch):
    db,manager,port,state,pending,events=setup
    port.req.content='Use the connector to verify current evidence. Do not modify anything.'
    state.update(messages=[],pending=[])
    job={'id':'job123','kind':'verification','state':'queued'}
    manager.invoke.side_effect=[{'structuredContent':job},
        {'structuredContent':{**job,'state':'running'}},
        {'structuredContent':{**job,'state':'running'}},
        {'structuredContent':{**job,'state':'succeeded'}}]
    monkeypatch.setattr(runtime.asyncio,'sleep',AsyncMock())
    async def run():
        call=pending('read-submit','structure')
        for status in ('queued','running','running','succeeded'):
            result=await port.dispatch(state,call)
            assert not result.get('waiting')
            state['messages'].append(result['message'])
            state['evidence']=result['evidence']
            state.update(await port.followup(state,call,result))
            assert runtime.operations.jobs(state['evidence'])[('direct-fixture','job123')]['state']==status
            if status!='succeeded':
                call=state['pending'].pop()
                assert call['monitor']['job_id']=='job123'
        assert not state['pending']
        assert not any(job['state'] in runtime.operations.ACTIVE
                       for job in runtime.operations.jobs(state['evidence']).values())
        assert set(r['status'] for r in state['evidence']['tool_receipts'])=={'returned'}
    asyncio.run(run())
    assert [c.args[1] for c in manager.invoke.await_args_list]==['structure','job_status','job_status','job_status']



def test_model_status_poll_fresh_but_replayed_operation_stays_durable(setup):
    db,manager,port,state,pending,events=setup
    job={'id':'job123','kind':'verification','state':'running'}
    manager.invoke.side_effect=[{'structuredContent':job},{'structuredContent':{**job,'state':'succeeded'}}]
    async def run():
        first=pending('poll-1','job_status')
        first['call']['function']['arguments']={'job_id':'job123'}
        result=await port.dispatch(state,first)
        state['evidence']=result['evidence']
        replay=await port.dispatch(state,first)
        assert manager.invoke.await_count==1
        assert runtime.operations.jobs(replay['evidence'])[('direct-fixture','job123')]['state']=='running'
        second=pending('poll-2','job_status')
        second['call']['function']['arguments']={'job_id':'job123'}
        result=await port.dispatch(state,second)
        state['evidence']=result['evidence']
        assert runtime.operations.jobs(state['evidence'])[('direct-fixture','job123')]['state']=='succeeded'
        third=pending('poll-3','job_status')
        third['call']['function']['arguments']={'job_id':'job123'}
        result=await port.dispatch(state,third)
        assert result['evidence']['tool_receipts'][-1]['status']=='reused'
    asyncio.run(run())
    assert manager.invoke.await_count==2




















def test_native_proposal_dispatches_without_external_plan_binding(setup):
    db,manager,port,state,pending,events=setup
    manager.invoke.return_value={'content':[{'type':'text','text':'actual workspace'}],'isError':False}
    state.update(adaptive_enabled=True,adaptive_plan={'state':'blocked'})
    result=asyncio.run(port.dispatch(state,pending('native','structure')))
    assert result['evidence']['tool_receipts'][0]['status']=='returned'
    manager.invoke.assert_awaited_once()

def test_skill_activation_is_not_connector_authority(setup):
    db,manager,port,state,pending,events=setup
    state['offered'].update(skill_activate={'skill':True},skill_read_reference={'skill':True})
    ref={'operation_id':'ref','call':{'function':{'name':'skill_read_reference','arguments':{'name':'evidence-research','path':'references/quality.md'}}}}
    assert 'error' in json.loads(asyncio.run(port.dispatch(state,ref))['message']['content'])
    call={'operation_id':'skill','call':{'function':{'name':'skill_activate','arguments':{'name':'evidence-research'}}}}
    result=asyncio.run(port.dispatch(state,call))
    state['evidence']=result['evidence']
    assert state['evidence']['skill_activity'][0]['action']=='activate'
    assert state['evidence']['skill_activity'][0]['sha256']
    loaded=asyncio.run(port.dispatch(state,ref))
    assert 'text' in json.loads(loaded['message']['content'])
    manager.invoke.assert_not_awaited()
    # Loading guidance must not change a reviewed mutation into a read.
    assert asyncio.run(port.dispatch(state,pending('write','read_detail')))['waiting']

def test_same_connector_mutation_invalidates_read_cache(setup):
    db,manager,port,state,pending,events=setup
    manager.invoke.return_value={'content':[{'type':'text','text':'old value'}],'isError':False}
    initial=asyncio.run(port.dispatch(state,pending('read','structure')))
    state['evidence']=initial['evidence']
    call=pending('write','read_detail')
    waiting=asyncio.run(port.dispatch(state,call))
    with closing(db()) as c,c:
        approval_store.decide(c,'run','personal','write',waiting['waiting']['digest'],True)
    manager.invoke.return_value={'content':[{'type':'text','text':'write acknowledged'}],'isError':False}
    state['evidence']=asyncio.run(port.dispatch(state,call))['evidence']
    manager.invoke.return_value={'content':[{'type':'text','text':'new value'}],'isError':False}
    fresh=asyncio.run(port.dispatch(state,pending('fresh','structure')))
    assert 'new value' in fresh['message']['content']
    assert manager.invoke.await_count==3


@pytest.mark.parametrize('thinking',[False,True])
def test_same_pinned_skill_guidance_reaches_native_model_and_synthesis(setup,monkeypatch,thinking):
    db,manager,port,state,pending,events=setup
    port.b['OLLAMA']='fixture';port.req.content='Use evidence research and explain the result.'
    port.req.context=32768;port.req.output_tokens=1024;port.req.think=thinking
    port.capacity=98304;port.current_builtins=lambda c:[]
    state['offered'].update(skill_activate={'skill':True},skill_read_reference={'skill':True})
    activation={'operation_id':'skill','call':{'function':{'name':'skill_activate',
        'arguments':{'name':'evidence-research'}}}}
    activated=asyncio.run(port.dispatch(state,activation))
    state['evidence']=activated['evidence']
    ref={'operation_id':'ref','call':{'function':{'name':'skill_read_reference',
        'arguments':{'name':'evidence-research','path':'references/quality.md'}}}}
    loaded=asyncio.run(port.dispatch(state,ref))
    state['evidence']=loaded['evidence']
    meta=state['evidence']['skill_activity'][0]
    with closing(db()) as c:
        mode=workspace_store.project(c,'personal')['settings']['memory_mode']
    state['evidence'].update(sources=[{'kind':'mcp','label':'M1','name':'structure','text':'Actual structure'}],
        memory={'mode':mode,'used':[],'episodes':[]})
    state.update(generation=1,messages=[{'role':'user','content':port.req.content}],metrics={'eval_count':0})
    expected=[{**{k:meta[k] for k in ('name','version','sha256')},'references':['references/quality.md']}]
    def check_prompt(messages):
        system=' '.join(m['content'] for m in messages if m['role']=='system')
        assert meta['sha256'] in system
        assert 'During synthesis' in system and 'Source quality and useful synthesis' in system
    async def stream(_endpoint,req,messages,*,tools=None,**kw):
        assert req.think is thinking
        check_prompt(messages)
        yield {'type':'model_result','text':'Draft', 'tool_calls':[],'metrics':{},'done_reason':'stop'}
    async def review(_endpoint,req,messages,schema,tokens,*,think=False):
        assert think is thinking
        check_prompt(messages)
        return {'sections':[{'text':'Actual structure','sources':['M1']}],'next_read':''},{}
    monkeypatch.setattr(runtime.model_backend,'stream_turn',stream)
    monkeypatch.setattr(runtime.model_backend,'complete_json',review)
    model=asyncio.run(port.model(state))
    assert model['messages']==state['messages']  # guidance was ephemeral, not duplicate history
    assert model['evidence']['skill_model_exposure']==expected
    result=asyncio.run(port.assess({**state,**model}))
    assert result['evidence']['skill_synthesis_exposure']==expected
    assert 'Actual structure [M1]' in result['answer']
    manager.invoke.assert_not_awaited()


def test_explicit_user_argument_mismatch_never_creates_approval(setup):
    db,manager,port,state,pending,events=setup
    port.req.content='Use read_detail with exactly {"value":"target"} after the prerequisite read.'
    call=pending('wrong','read_detail')
    call['call']['function']['arguments']={'value':'wrong'}
    rejected=asyncio.run(port.dispatch(state,call))
    assert 'do not match' in json.loads(rejected['message']['content'])['error']
    assert 'waiting' not in rejected
    assert not rejected['evidence']['external_attempts']
    assert rejected['evidence']['argument_proposal_rejections'][0]['reason']=='exact_user_argument_mismatch'
    manager.invoke.assert_not_awaited()
    with closing(db()) as c:
        assert approval_store.get(c,'run','personal','wrong') is None
        assert c.execute('SELECT COUNT(*) FROM tool_operations').fetchone()[0]==0
    state['evidence']=rejected['evidence']
    corrected=pending('correct','read_detail')
    corrected['call']['function']['arguments']={'value':'target'}
    accepted=asyncio.run(port.dispatch(state,corrected))
    assert accepted['waiting']['operation_id']=='correct'
    manager.invoke.assert_not_awaited()
    with closing(db()) as c:
        row=approval_store.get(c,'run','personal','correct')
        assert row['state']=='pending' and row['arguments']=={'value':'target'}


def test_missing_read_review_is_advisory_and_bounded(setup,monkeypatch):
    db,manager,port,state,pending,events=setup
    alias=pending('one','structure')['call']['function']['name']
    port.req.content='Get the structure of the record.'
    port.req.context=8192
    port.req.output_tokens=1024
    port.req.think=True
    port.b['OLLAMA']='fixture'
    state.update(answer='The structure was not retrieved.',completion_candidates=[alias],
                 metrics={'eval_count':0,'eval_duration':0,'load_duration':0})
    model=AsyncMock(return_value=({'requirements':[{'alias':alias,'source_span':'Get the structure'}]},
                                  {'eval_count':7}))
    monkeypatch.setattr(runtime.model_backend,'complete_json',model)
    result=asyncio.run(port.assess(state))
    assert result['assessment']['continue'] is True
    assert result['assessment']['requirements']==[{'alias':alias,'source_span':'Get the structure'}]
    assert result['metrics']['eval_count']==7
    assert model.await_args.kwargs['think'] is True
    manager.invoke.assert_not_awaited()
    stopped=asyncio.run(port.assess({**state,**result}))
    assert stopped['assessment']['continue'] is False
    assert stopped['assessment']['complete'] is False
    assert 'not verified' in stopped['answer']
    assert model.await_count==1
    manager.invoke.assert_not_awaited()


@pytest.mark.parametrize('outcome',['complete','explicit','deny','rotate'])
def test_typed_approval_job_monitors_without_model_or_implicit_permission(setup,monkeypatch,tmp_path,outcome):
    """Pending provider status is workflow state, not another inference request."""
    from crew_core.contracts import TurnRequest
    from v1_migrations import migrate,accept_turn
    from engine_v2 import provider_exports as ex
    db,manager,port,state,_,events=setup
    sid='direct-reviewed-fixture';revision='c'*64
    snapshot=registry.ConnectorCatalog(sid,revision,normalize_catalog(sid,[
        {'name':'submit_deck','inputSchema':{'type':'object','properties':{'brief':{'type':'string'}},'required':['brief']}},
        {'name':'status_deck','inputSchema':{'type':'object','properties':{'id':{'type':'string'}},'required':['id']}},
    ]))
    manager.snapshots=[snapshot];port.b['USERNAME']='synthetic-monitor'
    port.req.content='Create the synthetic deck and wait for completion.'
    monkeypatch.setenv('CREW_AI_PROFILE','primary')
    with closing(db()) as c,c:
        migrate(c)
        for tool in snapshot.catalog.tools:
            registry.review_tool(c,[snapshot],project_id='personal',server_id=sid,tool_name=tool.name,
                schema_digest=tool.schema_digest,connection_revision=revision,expected_risk=tool.risk)
        scope=workspace_store.host_v1_scope(c,'personal',port.b['USERNAME'])
        accept_turn(c,scope,TurnRequest(client_request_id='monitor',mode='standard',user_text=port.req.content),existing_run_id='run')
        tools={g.tool.name:g for g in port.view(c).tools}
    submit=ex.grant_key(tools['submit_deck']);status=ex.grant_key(tools['status_deck'])
    assert submit['risk']==status['risk']=='approval_required'
    policy={'adapter':ex.ADAPTER,'scope':ex.scope_key(scope),'review_revision':'fixture-review',
            'endpoint':'https://provider.example/mcp','path_prefix':'/exports/users/synthetic/',
            'identity_rule':'presentation_id_segment','submit':[submit],'status':status}
    contract=tmp_path/'policy.json';contract.write_text(json.dumps({'schema':1,'contracts':[policy]}));contract.chmod(0o600)
    monkeypatch.setenv('CREW_PROVIDER_EXPORT_CONTRACTS',str(contract))
    alias=tools['submit_deck'].tool.alias;job='task-monitor-123'
    call={'operation_id':'submit','call':{'id':'submit','function':{'name':alias,'arguments':{'brief':'synthetic'}}}}
    state.update(offered={alias:{k:v for k,v in submit.items() if k!='risk'}},messages=[],pending=[],job_monitors={})
    if outcome=='explicit':state['explicit_operation']={'provider_review':ex.review_marker(policy,submit)}
    def result(phase):
        data={'id':job,'status':phase}
        if phase=='completed':data['data']={'path':'/exports/users/synthetic/p-fixture/deck.pptx','presentation_id':'p-fixture'}
        return {'isError':False,'structuredContent':data,'content':[{'type':'text','text':json.dumps(data)}]}
    manager.invoke.side_effect=[result('pending'),result('pending'),result('completed')]
    monkeypatch.setattr(runtime.asyncio,'sleep',AsyncMock())
    async def run():
        async def apply(call):
            r=await port.dispatch(state,call)
            assert r.get('waiting')
            with closing(db()) as c,c:approval_store.decide(c,'run','personal',call['operation_id'],r['waiting']['digest'],True)
            return await port.dispatch(state,call)
        initial=await apply(call);state['evidence']=initial['evidence'];state['messages'].append(initial['message'])
        state.update(await port.followup(state,call,initial))
        assert len(state['pending'])==1, 'Backend must schedule exact status without another model turn'
        poll=state['pending'].pop();assert poll['call']['function']['arguments']=={'id':job}
        assert poll['monitor']['provider_policy']==ex.canonical_digest(policy)
        assert manager.invoke.await_count==1
        waiting=await port.dispatch(state,poll)
        assert waiting.get('waiting') and manager.invoke.await_count==1
        if outcome=='rotate':
            contract.write_text(json.dumps({'schema':1,'contracts':[{**policy,'review_revision':'rotated'}]}))
        with closing(db()) as c,c:
            receipt=approval_store.get(c,'run','personal',poll['operation_id'])
            assert receipt['arguments']=={'id':job}
            approval_store.decide(c,'run','personal',poll['operation_id'],waiting['waiting']['digest'],outcome!='deny')
        observed=await port.dispatch(state,poll)
        state['evidence']=observed['evidence'];state['messages'].append(observed['message'])
        state.update(await port.followup(state,poll,observed))
        if outcome not in ('complete','explicit'):
            assert manager.invoke.await_count==1 and not state['pending']
            assert next(iter(state['job_monitors'].values()))['stopped']
            return
        assert manager.invoke.await_count==2 and len(state['pending'])==1
        second_poll=state['pending'].pop()
        assert second_poll['operation_id']!=poll['operation_id']
        assert second_poll['call']['function']['arguments']=={'id':job}
        terminal=await apply(second_poll)
        state['evidence']=terminal['evidence'];state['messages'].append(terminal['message'])
        state.update(await port.followup(state,second_poll,terminal))
        assert not state['pending'] and manager.invoke.await_count==3
        assert runtime.operations.jobs(state['evidence'])[(sid,job)]['state']=='completed'
        with closing(db()) as c:
            admission,=ex.admit(c,scope,'run',policy)
            assert admission.job_id==job and admission.submit_op=='submit'
            assert approval_store.get(c,'run','personal',poll['operation_id'])['state']=='completed'
            assert approval_store.get(c,'run','personal',second_poll['operation_id'])['state']=='completed'
    asyncio.run(run())


def test_progressive_exposure_is_used_by_runtime_and_preserves_discovery(setup,monkeypatch):
    db,manager,port,state,pending,events=setup
    port.b['OLLAMA']='fixture';port.req.content='tool_184';port.req.context=262144
    port.req.output_tokens=1024;port.capacity=783360;port.current_builtins=lambda c:[]
    snapshot=registry.ConnectorCatalog('large','connection',normalize_catalog('large',[
        {'name':f'tool_{i}', 'description':'details '*75, 'inputSchema':{'type':'object'},
         'annotations':{'readOnlyHint':True}} for i in range(185)]))
    manager.snapshots=[snapshot]
    with closing(db()) as c,c:
        for tool in snapshot.catalog.tools:
            registry.review_tool(c,[snapshot],project_id='personal',server_id=tool.server_id,
                tool_name=tool.name,schema_digest=tool.schema_digest,connection_revision='connection',expected_risk=tool.risk)
    target=next(t.alias for t in snapshot.catalog.tools if t.name=='tool_184')
    state.update(generation=0,messages=[{'role':'user','content':port.req.content}],
                 metrics={'eval_count':0})
    monkeypatch.setattr(runtime.capability_index,'local_endpoint',lambda _:False)
    seen=[]
    async def stream(_endpoint,_req,messages,*,tools=None,**kw):
        seen.append({t['function']['name'] for t in tools})
        yield {'type':'model_result','text':'fixture','tool_calls':[],'metrics':{},
               'done_reason':'stop','model_trace':{}}
    monkeypatch.setattr(runtime.model_backend,'stream_turn',stream)
    result=asyncio.run(port.model(state))
    assert target in seen[0] and 'tool_search' in seen[0]
    hidden=next(t.alias for t in snapshot.catalog.tools if t.alias not in seen[0])
    assert len(seen[0])<185
    trace=next(e for e in events if e.get('type')=='model_trace')['native_schema_exposure']
    assert trace['selected']+trace['hidden']==185
    asyncio.run(port.model({**state,'query':hidden}))
    assert hidden in seen[1]
