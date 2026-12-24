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
    port.run_id='run';port.manager=manager;port.project='personal'
    events=[]
    monkeypatch.setattr(runtime,'get_stream_writer',lambda:events.append)
    monkeypatch.setattr(runtime,'validate_files',lambda *args:None)
    state={'offered':offered,'memory_revision':0,'evidence':{'sources':[],'warnings':[],'mcp':[],
        'tool_receipts':[],'external_attempts':[],'python':[]}}
    def pending(operation, name):
        return {'operation_id':operation,'call':{'id':operation,'function':{'name':aliases[name],'arguments':{}}}}
    return db,manager,port,state,pending,events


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
def test_real_coverage_node_routes_read_repair_or_finishes_checked_partial(setup,monkeypatch,outcome):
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
    def supported(requirement,text,label):
        return {'requirement':requirement,'status':'supported','text':text,'sources':[label],'gap':''}
    first={'requirements':[supported('Structure','actual structure','M1'),
        {'requirement':'Details','status':'missing','text':'','sources':[],'gap':'Retrieve actual details'}]}
    second={'requirements':[supported('Structure','actual structure','M1'),supported('Details','actual detail','M2')]}
    more_evidence=outcome!='same'
    if outcome=='review_failure':
        replies=[(first,{}),runtime.model_backend.ModelFailure('fixture','review',0)]
    elif outcome=='validation_repair':
        invalid={'requirements':[supported('Structure','invented version 9.8.7','M1'),first['requirements'][1]]}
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
        assert 'Still unverified: Details' in finalized[0]['answer']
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
                 metrics={'eval_count':0},assessment={'basis':'fixture','continue':True,'coverage':[
                     {'requirement':'Details','status':'missing','gap':'more detail'}]})
    with closing(db()) as c:
        allowed={t.tool.alias for t in port.view(c).tools if t.grant.risk=='read'}
    async def stream(_endpoint,_req,messages,*,tools=None,**kw):
        assert {t['function']['name'] for t in tools}==allowed
        assert 'Coverage gaps' in messages[0]['content']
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


@pytest.mark.parametrize('thinking',[True,False])
def test_single_intent_missing_native_call_uses_unified_adaptive_planner(setup,monkeypatch,thinking):
    from engine_v2 import operations
    db,manager,port,state,pending,events=setup
    port.req.content='Call the native MCP tool resource_status for resource_id r123. Report its current state. Do not modify anything.'
    port.req.think=thinking;port.req.output_tokens=256
    port.b['OLLAMA']='fixture';port.capacity=20000
    with closing(db()) as c:
        contract=operations.catalog_mentions(port.req.content,port.view(c).tools)
    state.update(adaptive_enabled=True,generation=0,discovery_hints=contract,query=port.req.content,
                 messages=[{'role':'user','content':port.req.content}],metrics={'eval_count':0,'eval_duration':0,'load_duration':0},pending=[])
    assert port.initial_adaptive_plan(state)
    assert port.needs_adaptive_plan(state)
    alias=pending('status','resource_status')['call']['function']['name']
    plan=proposal([('g1','Call the native MCP tool resource_status for resource_id r123',
        'Read resource_status for r123',alias,{'resource_id':'wrong'},[])],read_only=True)
    planner=AsyncMock(side_effect=[(plan,{'eval_count':3}),(proposal([],read_only=True),{})])
    monkeypatch.setattr(runtime.model_backend,'complete_json',planner)
    manager.invoke.return_value={'structuredContent':{'id':'r123','state':'active'},'content':[],'isError':False}
    async def run():
        state.update(await port.plan_adaptive(state))
        assert 'explicit_operation' not in state
        assert state['pending'][0]['call']['function']['arguments']=={'resource_id':'r123'}
        manager.invoke.assert_not_awaited()
        result=await port.dispatch(state,state['pending'].pop())
        state['evidence']=result['evidence'];state['messages'].append(result['message'])
        state.update(await port.plan_adaptive(state))
        assert state['adaptive_plan']['state']=='complete'
        assert state['evidence']['adaptive_plan']['complete']
        assert len(state['evidence']['tool_receipts'])==1
        assert state['metrics']['eval_count']==3
    asyncio.run(run())
    assert planner.await_count==2
    assert all(call.kwargs['think'] is thinking for call in planner.await_args_list)
    manager.invoke.assert_awaited_once()



@pytest.mark.parametrize('thinking',[True,False])
def test_advertised_service_routes_both_modes_before_native_model(setup,monkeypatch,thinking):
    """A service-directed multi-goal prompt with no literal tool name."""
    from engine_v2 import operations
    from langgraph.checkpoint.memory import InMemorySaver

    db,manager,port,state,pending,events=setup
    binding=connectors._Binding('direct-fixture','https://custom-stage.invalid/mcp','epoch','')
    live=SimpleNamespace(binding=binding,session=SimpleNamespace(server_names=('Atlas Service',)),active=True)
    manager.connector_names=connectors.ConnectorManager({'direct-fixture':live},[]).connector_names
    port.req.content=('Use Atlas Service to inspect the current resource and retrieve its related material. '
                      'Return the current results. Do not modify files, merge or deploy anything.')
    port.req.think=thinking;port.req.output_tokens=1024;port.req.context=8192
    port.capacity=24000;port.b['OLLAMA']='fixture'
    with closing(db()) as c:
        view=port.view(c)
        contract=operations.catalog_mentions(port.req.content,view.tools,view.diagnostics,manager.connector_names)
    assert contract['servers']==['direct-fixture']
    assert not contract['tools'] and 'allows_action' not in contract
    state.update(adaptive_enabled=True,generation=0,discovery_hints=contract,query=port.req.content,
        messages=[{'role':'user','content':port.req.content}],pending=[],job_monitors={},
        metrics={'eval_count':0,'eval_duration':0,'load_duration':0})
    first=pending('first','structure')['call']['function']['name']
    second=pending('second','document')['call']['function']['name']
    draft=proposal([('g1','retrieve its related material','Retrieve related material',second,{},[])],
        servers=['direct-fixture'],read_only=True)
    llm=AsyncMock(side_effect=[(draft,{}),(proposal([('g2','inspect the current resource','Inspect current resource',first,{},[])],servers=['direct-fixture'],read_only=True),{}),(proposal([],servers=['direct-fixture'],read_only=True),{})])
    monkeypatch.setattr(runtime.model_backend,'complete_json',llm)
    manager.invoke.side_effect=[
        {'structuredContent':{'document':'actual'},'content':[],'isError':False},
        {'structuredContent':{'structure':'actual'},'content':[],'isError':False}]
    async def prepare():return state
    async def assess(current):return {}
    async def finalize(current):return None
    port.prepare=prepare;port.assess=assess;port.finalize=finalize
    port.model=AsyncMock(side_effect=AssertionError('Speculative native model must not route this request'))
    graph=workflow.build(port,InMemorySaver())
    result=asyncio.run(graph.ainvoke({}, {'configurable':{'thread_id':'advertised-service'}},durability='sync'))
    port.model.assert_not_awaited()
    assert result['adaptive_plan']['state']=='complete'
    assert result['evidence']['adaptive_plan']['complete']
    assert [r['tool_name'] for r in result['evidence']['tool_receipts']]==['document','structure']
    assert [call.args[1] for call in manager.invoke.await_args_list]==['document','structure']
    assert all(call.kwargs['think'] is thinking for call in llm.await_args_list)
    offered=json.loads(llm.await_args_list[1].args[2][-1]['content'])['reviewed_tools']
    assert all('Atlas Service' in tool['service_names'] for tool in offered)
    # Reconciliation recovers missing goals without broadening accepted read-only scope.
    assert result['adaptive_plan']['scope']['read_only'] is True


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

@pytest.mark.parametrize('thinking',[True,False])
@pytest.mark.parametrize('separate_terminal_goal',[True,False])
def test_adaptive_plan_reconciles_monitored_terminal_receipt_for_all_goal_shapes(setup,monkeypatch,thinking,separate_terminal_goal):
    db,manager,port,state,pending,events=setup
    port.req.content='Inspect the structure, verify its current document, and return the terminal verification result.'
    port.req.think=thinking;port.req.output_tokens=1024;port.req.context=8192
    port.capacity=24000;port.b['OLLAMA']='fixture'
    first=pending('proposal','structure')
    aliases={name:pending('unused',name)['call']['function']['name'] for name in ('structure','document','job_status')}
    state.update(adaptive_enabled=True,generation=1,query=port.req.content,discovery_hints={},
        messages=[{'role':'user','content':port.req.content},{'role':'assistant','content':'','tool_calls':[first['call']]}],
        pending=[first],metrics={'eval_count':0,'eval_duration':0,'load_duration':0})
    goals=['Inspect structure','Verify document']
    rows=[('g1','Inspect the structure',goals[0],aliases['structure'],{},[]),
        ('g2','verify its current document',goals[1],aliases['document'],{},['g1'])]
    if separate_terminal_goal:
        goals.append('Return terminal result')
        rows.append(('g3','return the terminal verification result',goals[-1],aliases['job_status'],None,['g2']))
    plan=proposal(rows,answers=() if separate_terminal_goal else ('return the terminal verification result',))
    responses=[(plan,{})]
    if separate_terminal_goal:
        responses.append(({'decision':'invoke','alias':aliases['job_status'],'arguments':{'job_id':'job123'},
                           'reason':'Observe the current verification job'},{}))
    responses.append((proposal([]),{}))
    llm=AsyncMock(side_effect=responses)
    monkeypatch.setattr(runtime.model_backend,'complete_json',llm)
    monkeypatch.setattr(runtime.asyncio,'sleep',AsyncMock())
    job={'id':'job123','kind':'verification','state':'queued'}
    manager.invoke.side_effect=[{'structuredContent':{'value':'structure'}},
        {'structuredContent':job},{'structuredContent':{**job,'state':'running'}},
        {'structuredContent':{**job,'state':'succeeded'}}]
    async def run():
        state.update(await port.plan_adaptive(state))
        for name in ('structure','document','job_status','job_status'):
            call=state['pending'].pop()
            assert call['call']['function']['name']==aliases[name]
            result=await port.dispatch(state,call)
            state['messages'].append(result['message']);state['evidence']=result['evidence']
            state.update(await port.followup(state,call,result))
            if not state.get('pending'):
                state.update(await port.plan_adaptive(state))
        assert not state['pending']
        assert state['adaptive_plan']['state']=='complete'
        plan=state['evidence']['adaptive_plan']
        assert plan['complete'] and not plan['coverage_missing']
        assert len(plan['steps'])==len(goals)
        terminal=state['evidence']['tool_receipts'][-1]
        assert terminal['monitor_job_id']=='job123' and terminal['status']=='returned'
        if separate_terminal_goal:
            assert plan['steps'][-1]['label']==terminal['label']==plan['steps'][-2]['label']
            assert state['adaptive_plan']['steps'][-1]['operation_id']==terminal['operation_id']
        assert len(state['evidence']['tool_receipts'])==4
        assert llm.await_count==len(responses)
        assert all(c.kwargs['think'] is thinking for c in llm.await_args_list)
    asyncio.run(run())
    assert [c.args[1] for c in manager.invoke.await_args_list]==['structure','document','job_status','job_status']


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


@pytest.mark.parametrize('thinking',[True,False])
def test_scoped_adaptive_repair_dispatches_next_read_without_replacing_contract(setup,monkeypatch,thinking):
    db,manager,port,state,pending,events=setup
    port.req.content='Use the fixture to inspect structure and read its document. Do not modify anything.'
    port.req.think=thinking;port.req.output_tokens=256;port.b['OLLAMA']='fixture';port.capacity=20000
    with closing(db()) as c:
        view=port.view(c)
        alias=next(g.tool.alias for g in view.tools if g.tool.name=='document')
    contract={'servers':['direct-fixture'],'tools':[]}
    state.update(adaptive_enabled=True,discovery_hints=contract,assessment={'continue':True,'mode':'research',
                 'coverage':[{'requirement':'Read document','status':'missing'}]},query=port.req.content,
                 generation=1,messages=[{'role':'user','content':port.req.content}],pending=[],
                 metrics={'eval_count':0,'eval_duration':0,'load_duration':0})
    plan=proposal([('g1','read its document','Read document',alias,{},[])],read_only=True)
    planner=AsyncMock(side_effect=[(plan,{'eval_count':1}),(plan,{'eval_count':2})])
    monkeypatch.setattr(runtime.model_backend,'complete_json',planner)
    assert port.needs_adaptive_plan(state)
    result=asyncio.run(port.plan_adaptive(state))
    assert result['pending'][0]['call']['function']=={'name':alias,'arguments':{}}
    assert 'explicit_operation' not in result and 'operation_contract' not in result
    assert 'read_detail' not in planner.await_args.args[2][-1]['content']
    assert all(c.kwargs['think'] is thinking for c in planner.await_args_list)
    manager.invoke.assert_not_awaited()


@pytest.mark.parametrize('thinking',[True,False])
def test_adaptive_plan_recovers_unrecognized_connector_workflow_from_observation(setup,monkeypatch,thinking):
    """Original native turn chose only the second read; both goals must run."""
    db,manager,port,state,pending,events=setup
    port.req.content='Inspect the structure and read the document without modifying anything.'
    port.req.think=thinking;port.req.output_tokens=1024;port.req.context=8192
    port.capacity=24000;port.b['OLLAMA']='fixture'
    state.update(adaptive_enabled=True,generation=1,query=port.req.content,
                 discovery_hints={},
                 metrics={'eval_count':0,'eval_duration':0,'load_duration':0})
    proposed=pending('initial','document')
    state['messages']=[{'role':'user','content':port.req.content},
                       {'role':'assistant','content':'','tool_calls':[proposed['call']]}]
    state['pending']=[proposed]
    first=pending('first','structure')['call']['function']['name']
    second=proposed['call']['function']['name']
    draft=proposal([('g2','read the document','Read document',second,{},[])],read_only=True)
    llm=AsyncMock(side_effect=[(draft,{'eval_count':7}),(proposal([('g1','Inspect the structure','Inspect structure',first,{},[])],read_only=True),{'eval_count':9}),(proposal([],read_only=True),{})])
    monkeypatch.setattr(runtime.model_backend,'complete_json',llm)
    manager.invoke.side_effect=[
        {'structuredContent':{'document':'actual'},'content':[],'isError':False},
        {'structuredContent':{'structure':'actual'},'content':[],'isError':False}]
    assert port.needs_adaptive_plan(state)
    async def run():
        state.update(await port.plan_adaptive(state))
        manager.invoke.assert_not_awaited()
        assert state['pending'][0]['call']['function']['name']==second
        assert state['pending'][0]['operation_id']!='initial'
        for name in (second,first):
            queued=state['pending'].pop()
            assert queued['call']['function']['name']==name
            dispatched=await port.dispatch(state,queued)
            state['messages'].append(dispatched['message'])
            state['evidence']=dispatched['evidence']
            state.update(await port.plan_adaptive(state))
        assert state['adaptive_plan']['state']=='complete' and not state['pending']
        assert state['evidence']['adaptive_plan']['complete']
        assert [r['tool_name'] for r in state['evidence']['tool_receipts']]==['document','structure']
        assert all(r['operation_id'].startswith('adaptive-') for r in state['evidence']['tool_receipts'])
        assert state['metrics']['eval_count']==16
    asyncio.run(run())
    assert [c.args[1] for c in manager.invoke.await_args_list]==['document','structure']
    assert all(c.kwargs['think'] is thinking for c in llm.await_args_list)
    assert llm.await_count==3


@pytest.mark.parametrize('repair',[True,False])
def test_invalid_reconciliation_cannot_claim_completion_or_erase_receipts(setup,monkeypatch,repair):
    db,manager,port,state,pending,events=setup
    port.req.content='Inspect the structure and read the document.'
    port.req.think=False;port.req.output_tokens=1024;port.capacity=24000;port.b['OLLAMA']='fixture'
    first=pending('first','structure')['call']['function']['name']
    second=pending('second','document')['call']['function']['name']
    state.update(adaptive_enabled=True,generation=0,discovery_hints={},query=port.req.content,
        messages=[{'role':'user','content':port.req.content}],pending=[],
        metrics={'eval_count':0,'eval_duration':0,'load_duration':0})
    corrected=proposal([('g1','Inspect the structure','Inspect',first,{},[]),
        ('g2','read the document','Read',second,{},[])],read_only=True)
    invalid=proposal([('g3','not in the request','Invented',second,{},[])],read_only=True)
    llm=AsyncMock(side_effect=[(corrected,{}),(invalid,{}),(proposal([],read_only=True) if repair else invalid,{})])
    monkeypatch.setattr(runtime.model_backend,'complete_json',llm)
    manager.invoke.return_value={'structuredContent':{'value':'actual'},'content':[],'isError':False}
    async def run():
        state.update(await port.plan_adaptive(state))
        assert llm.await_count==1
        for alias in (first,second):
            queued=state['pending'].pop()
            assert queued['call']['function']['name']==alias
            actual=await port.dispatch(state,queued)
            state['evidence']=actual['evidence'];state['messages'].append(actual['message'])
            state.update(await port.plan_adaptive(state))
        assert llm.await_count==3
        assert len(state['adaptive_plan']['objective_coverage'])==2
        assert len(state['evidence']['tool_receipts'])==2
        assert state['adaptive_plan']['state']==('complete' if repair else 'blocked')
        assert state['evidence']['adaptive_plan']['complete'] is repair
        if not repair:
            assert 'The workflow is incomplete' in state['answer']
    asyncio.run(run())


@pytest.mark.parametrize('thinking',[True,False])
def test_duplicate_read_goals_do_not_starve_independent_approval(setup,monkeypatch,thinking):
    db,manager,port,state,pending,events=setup
    port.req.content='Inspect the structure, read the same structure, then request the reviewed read_detail operation.'
    port.req.think=thinking;port.req.output_tokens=1024;port.req.context=8192
    port.capacity=24000;port.b['OLLAMA']='fixture'
    first=pending('original','structure')
    detail=pending('other','read_detail')['call']['function']['name']
    alias=first['call']['function']['name']
    state.update(adaptive_enabled=True,generation=1,query=port.req.content,discovery_hints={},
        messages=[{'role':'user','content':port.req.content},{'role':'assistant','content':'','tool_calls':[first['call']]}],
        pending=[first],metrics={'eval_count':0,'eval_duration':0,'load_duration':0})
    plan=proposal([
        ('g1','Inspect the structure','Inspect structure',alias,{},[]),
        ('g2','read the same structure','Read same structure',alias,None,['g1']),
        ('g3','request the reviewed read_detail operation','Request detail',detail,{},['g2'])])
    monkeypatch.setattr(runtime.model_backend,'complete_json',AsyncMock(side_effect=[
        (plan,{}),({'decision':'invoke','alias':alias,'arguments':{},'reason':'Repeat same resolved read'}, {}),(proposal([]),{}),(proposal([]),{})]))
    manager.invoke.side_effect=[
        {'structuredContent':{'value':'actual read'},'content':[],'isError':False},
        {'structuredContent':{'value':'approved detail'},'content':[],'isError':False}]
    async def run():
        state.update(await port.plan_adaptive(state))
        read=state['pending'].pop()
        out=await port.dispatch(state,read)
        state['messages'].append(out['message']);state['evidence']=out['evidence']
        state.update(await port.plan_adaptive(state))
        assert [p['call']['function']['name'] for p in state['pending']]==[detail]
        assert manager.invoke.await_count==1
        assert state['adaptive_plan']['steps'][1]['shared_receipt_from']=='g1'
        write=state['pending'].pop()
        waiting=await port.dispatch(state,write)
        assert waiting.get('waiting') and manager.invoke.await_count==1
        with closing(db()) as c,c:
            approval_store.decide(c,'run','personal',write['operation_id'],waiting['waiting']['digest'],True)
        out=await port.dispatch(state,write)
        state['messages'].append(out['message']);state['evidence']=out['evidence']
        state.update(await port.plan_adaptive(state))
        assert state['adaptive_plan']['state']=='complete'
        assert state['evidence']['adaptive_plan']['complete']
        assert [r['tool_name'] for r in state['evidence']['tool_receipts']]==['structure','read_detail']
        assert manager.invoke.await_count==2
    asyncio.run(run())


@pytest.mark.parametrize('thinking',[False,True])
@pytest.mark.parametrize('blocked',[False,True])
def test_adaptive_read_receipts_are_not_the_answer(setup,monkeypatch,thinking,blocked):
    """Actual plan/dispatch/coverage nodes; no connector-name routing."""
    from engine_v2 import adaptive
    import answer_grounding as grounding
    db,manager,port,state,pending,events=setup
    port.req.content='Use the reviewed tool to fetch the document about the latest stable release, explain its findings and cite sources.'
    port.req.think=thinking;port.req.output_tokens=1024;port.req.context=16384
    port.capacity=48000;port.b['OLLAMA']='fixture';port.current_builtins=lambda c:[]
    with closing(db()) as c:
        memory={'mode':workspace_store.project(c,'personal')['settings']['memory_mode'],'used':[],'episodes':[]}
    state['evidence']['memory']=memory
    alias=pending('proposed','document')['call']['function']['name']
    state.update(adaptive_enabled=True,generation=1,discovery_hints={},query=port.req.content,
        messages=[{'role':'user','content':port.req.content}],pending=[],
        metrics={'eval_count':0,'eval_duration':0,'load_duration':0})
    plan=proposal([('g1','fetch the document','Fetch the document',alias,{},[])],
        answers=('explain its findings','cite sources'),read_only=True)
    reviewer=AsyncMock(side_effect=[(plan,{}),(proposal([],read_only=True),{}),
        ({'requirements':[{'requirement':'Findings','status':'supported',
            'text':'Actual document findings','sources':['M1'],'gap':''}]},{})])
    monkeypatch.setattr(runtime.model_backend,'complete_json',reviewer)
    manager.invoke.return_value={'content':[{'type':'text','text':'Actual document findings'}],'isError':False}
    async def run():
        state.update(await port.plan_adaptive(state))
        assert len(state['adaptive_plan']['steps'])==1
        assert state['adaptive_plan']['answer_requirements']==['explain its findings','cite sources']
        actual=await port.dispatch(state,state['pending'].pop())
        state['evidence']=actual['evidence'];state['messages'].append(actual['message'])
        state.update(await port.plan_adaptive(state))
        assert state['adaptive_plan']['state']=='complete'
        if blocked:state['adaptive_plan'].update(state='blocked',reason='An unresolved requirement')
        state['operation_contract']={'requires_live':True,'allows_action':True,'broad_action':True}
        result=await port.assess(state)
        evidence=result['evidence']
        assert evidence['operation_verification']['complete'] is not blocked
        assert 'requested native action' not in evidence['operation_verification']['missing']
        assert evidence['grounding_review']['status']=='source_anchors_checked'
        assert result['assessment']['mode']=='research'
        assert 'Actual document findings [M1]' in result['answer']
        assert grounding.verify_section_receipt(result['answer'],evidence['grounding_review'],evidence['sources'])
        assert not result['assessment']['continue']
        assert 'Verified operation plan' not in result['answer']
    asyncio.run(run())
    assert reviewer.await_count==3
    assert all(c.kwargs['think'] is thinking for c in reviewer.await_args_list)
    manager.invoke.assert_awaited_once()


@pytest.mark.parametrize('thinking',[False,True])
def test_completed_adaptive_research_gap_only_exposes_reads(setup,monkeypatch,thinking):
    """A source-coverage extension cannot reopen an approval-required action."""
    db,manager,port,state,pending,events=setup
    port.req.content='Read the document, then explain its findings.'
    port.req.think=thinking;port.req.output_tokens=1024;port.req.context=16384
    port.capacity=48000;port.b['OLLAMA']='fixture'
    alias=pending('proposed','document')['call']['function']['name']
    write_alias=pending('prohibited','read_detail')['call']['function']['name']
    state.update(adaptive_enabled=True,generation=1,discovery_hints={},
        query='findings',messages=[{'role':'user','content':port.req.content}],pending=[],
        assessment={'continue':True,'mode':'research','coverage':[{'requirement':'Findings','status':'missing'}]},
        metrics={'eval_count':0,'eval_duration':0,'load_duration':0})
    plan=proposal([('g1','Read the document','Read the document',alias,{},[])],
        answers=('explain its findings',),read_only=True)
    reviewer=AsyncMock(side_effect=[(plan,{}),(plan,{})])
    monkeypatch.setattr(runtime.model_backend,'complete_json',reviewer)
    result=asyncio.run(port.plan_adaptive(state))
    assert result['pending'][0]['call']['function']['name']==alias
    assert write_alias not in reviewer.await_args.args[2][-1]['content']
    manager.invoke.assert_not_awaited()


@pytest.mark.parametrize('thinking',[False,True])
@pytest.mark.parametrize('failed_stage',['full_plan','receipt_reconciliation'])
def test_model_only_planning_failure_recovers_without_replaying_validated_stages(setup,monkeypatch,thinking,failed_stage):
    db,manager,port,state,pending,events=setup
    port.req.content='Inspect the structure, then retrieve the document. Do not modify anything.'
    port.req.think=thinking;port.req.output_tokens=1024;port.req.context=8192
    port.capacity=21504;port.b['OLLAMA']='fixture'
    state.update(adaptive_enabled=True,generation=0,discovery_hints={},query=port.req.content,
        messages=[{'role':'user','content':port.req.content}],pending=[],job_monitors={},
        metrics={'eval_count':0,'eval_duration':0,'load_duration':0})
    first=pending('first','structure')['call']['function']['name']
    second=pending('second','document')['call']['function']['name']
    plan=proposal([('g1','Inspect the structure','Inspect the structure',first,{},[]),
        ('g2','retrieve the document','retrieve the document',second,{},['g1'])],read_only=True)
    stages=[('full_plan',plan),('receipt_reconciliation',proposal([],read_only=True))]
    replies=[]
    for name,payload in stages:
        if name==failed_stage:
            replies.append(runtime.model_backend.ModelFailure('ReadError','receiving model output',1.2))
        replies.append((payload,{'eval_count':1}))
    llm=AsyncMock(side_effect=replies)
    monkeypatch.setattr(runtime.model_backend,'complete_json',llm)
    manager.invoke.side_effect=[{'structuredContent':{'structure':'actual'},'content':[],'isError':False},
        {'structuredContent':{'document':'actual'},'content':[],'isError':False}]
    async def run():
        state.update(await port.plan_adaptive(state))
        for _ in range(2):
            assert len(state['pending'])==1
            result=await port.dispatch(state,state['pending'].pop())
            state['evidence']=result['evidence'];state['messages'].append(result['message'])
            state.update(await port.plan_adaptive(state))
        assert state['adaptive_plan']['state']=='complete'
        assert state['metrics']['eval_count']==2
        assert state['evidence']['planner_model_failures'][0]['planning_stage']==failed_stage
        assert state['evidence']['planner_model_failures'][0]['kind']=='ReadError'
    asyncio.run(run())
    assert llm.await_count==3
    assert all(call.kwargs['think'] is thinking for call in llm.await_args_list)
    assert [call.args[1] for call in manager.invoke.await_args_list]==['structure','document']

@pytest.mark.parametrize('thinking',[True,False])
def test_tool_discussion_does_not_dispatch_speculative_native_call(setup,monkeypatch,thinking):
    db,manager,port,state,pending,events=setup
    port.req.content='What does read_detail do? Do not call read_detail.'
    port.req.think=thinking;port.req.output_tokens=256;port.req.context=8192
    port.capacity=24000;port.b['OLLAMA']='fixture'
    proposed=pending('speculative','read_detail')
    with closing(db()) as c:
        hints=runtime.operations.catalog_mentions(port.req.content,port.view(c).tools)
    state.update(adaptive_enabled=True,generation=1,discovery_hints=hints,query=port.req.content,
        messages=[{'role':'user','content':port.req.content},{'role':'assistant','content':'','tool_calls':[proposed['call']]}],
        pending=[proposed],metrics={'eval_count':0,'eval_duration':0,'load_duration':0})
    plan=proposal([],answers=('What does read_detail do?',),read_only=True)
    llm=AsyncMock(side_effect=[(plan,{}),(plan,{})])
    monkeypatch.setattr(runtime.model_backend,'complete_json',llm)
    assert port.needs_adaptive_plan(state)
    state.update(asyncio.run(port.plan_adaptive(state)))
    assert state['planning_not_needed'] and not state['pending']
    assert not port.needs_adaptive_plan(state)
    assert not state.get('adaptive_plan')
    assert llm.await_count==2
    manager.invoke.assert_not_awaited()


@pytest.mark.parametrize('thinking',[True,False])
def test_progressive_read_dispatch_then_reconcile_missing_independent_read(setup,monkeypatch,thinking):
    db,manager,port,state,pending,events=setup
    port.req.content='Inspect the structure and read the document.'
    port.req.think=thinking;port.req.output_tokens=1024;port.req.context=8192
    port.capacity=24000;port.b['OLLAMA']='fixture'
    structure=pending('structure','structure')['call']['function']['name']
    document=pending('document','document')['call']['function']['name']
    state.update(adaptive_enabled=True,generation=0,discovery_hints={},query=port.req.content,
        messages=[{'role':'user','content':port.req.content}],pending=[],
        metrics={'eval_count':0,'eval_duration':0,'load_duration':0})
    first=proposal([('g1','Inspect the structure','Inspect structure',structure,{},[])],read_only=True)
    missing=proposal([('g2','read the document','Read document',document,{},[])],read_only=True)
    done=proposal([],read_only=True)
    llm=AsyncMock(side_effect=[(first,{}),(missing,{}),(done,{})])
    monkeypatch.setattr(runtime.model_backend,'complete_json',llm)
    manager.invoke.side_effect=[{'structuredContent':{'structure':'actual'},'content':[],'isError':False},
        {'structuredContent':{'document':'actual'},'content':[],'isError':False}]
    async def run():
        state.update(await port.plan_adaptive(state))
        assert llm.await_count==1, 'A safe read must not wait for a second full-plan review'
        for alias in (structure,document):
            queued=state['pending'].pop()
            assert queued['call']['function']['name']==alias
            actual=await port.dispatch(state,queued)
            state['evidence']=actual['evidence'];state['messages'].append(actual['message'])
            state.update(await port.plan_adaptive(state))
        assert state['adaptive_plan']['state']=='complete'
        assert state['evidence']['adaptive_plan']['complete']
        assert len(state['adaptive_plan']['steps'])==2
        assert [r['tool_name'] for r in state['evidence']['tool_receipts']]==['structure','document']
        assert 'actual' in llm.await_args_list[1].args[2][-1]['content']
    asyncio.run(run())
    assert all(c.kwargs['think'] is thinking for c in llm.await_args_list)


@pytest.mark.parametrize('thinking',[True,False])
def test_progressive_recovers_earlier_read_before_approval_and_stops_on_denial(setup,monkeypatch,thinking):
    db,manager,port,state,pending,events=setup
    port.req.content='Inspect the structure, then request the reviewed read_detail operation.'
    port.req.think=thinking;port.req.output_tokens=1024;port.req.context=8192
    port.capacity=24000;port.b['OLLAMA']='fixture'
    structure=pending('structure','structure')['call']['function']['name']
    detail=pending('detail','read_detail')['call']['function']['name']
    state.update(adaptive_enabled=True,generation=0,discovery_hints={},query=port.req.content,
        messages=[{'role':'user','content':port.req.content}],pending=[],
        metrics={'eval_count':0,'eval_duration':0,'load_duration':0})
    first=proposal([('g1','request the reviewed read_detail operation','Request detail',detail,{},[])])
    missing=proposal([('g2','Inspect the structure','Inspect structure',structure,{},[])])
    done=proposal([])
    llm=AsyncMock(side_effect=[(first,{}),(missing,{}),(done,{})])
    monkeypatch.setattr(runtime.model_backend,'complete_json',llm)
    manager.invoke.return_value={'structuredContent':{'structure':'actual'},'content':[],'isError':False}
    async def run():
        state.update(await port.plan_adaptive(state))
        assert state['pending'][0]['call']['function']['name']==structure
        actual=await port.dispatch(state,state['pending'].pop())
        state['evidence']=actual['evidence'];state['messages'].append(actual['message'])
        state.update(await port.plan_adaptive(state))
        write=state['pending'].pop()
        assert write['call']['function']['name']==detail
        waiting=await port.dispatch(state,write)
        assert waiting.get('waiting') and manager.invoke.await_count==1
        with closing(db()) as c,c:
            approval_store.decide(c,'run','personal',write['operation_id'],waiting['waiting']['digest'],False)
        actual=await port.dispatch(state,write)
        state['evidence']=actual['evidence'];state['messages'].append(actual['message'])
        state.update(await port.plan_adaptive(state))
        assert state['adaptive_plan']['state']=='blocked'
        assert not state['evidence']['adaptive_plan']['complete']
        assert not state['pending']
    asyncio.run(run())
    assert manager.invoke.await_count==1
    assert llm.await_count==3
