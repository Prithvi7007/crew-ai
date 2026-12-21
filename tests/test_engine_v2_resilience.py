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
    port.prepare=prepare;port.model=model;port.finalize=finalize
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
