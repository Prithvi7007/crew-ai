"""Engine V2: one native model/tool loop, durable interruption and finalization.

The graph owns no connector credentials and no intent classifier. Ports enforce
schema, scope, live grants, exact approvals and durable operation receipts.
"""
from typing import TypedDict
from langgraph.graph import StateGraph, START, END
from langgraph.types import interrupt


VERSION = 2


class State(TypedDict, total=False):
    messages: list
    evidence: dict
    memory_revision: int
    started: float
    metrics: dict
    generation: int
    # Retained fields keep old V2 checkpoints readable; only the observation
    # ledger drives the new policy.
    tool_progress: int
    stalled_rounds: int
    execution_observations: dict
    pending: list
    offered: dict
    query: str
    waiting: dict | None
    answer: str
    done_reason: str
    assessment: dict
    # Old checkpoints may contain operation_contract; it has no decision authority.
    operation_contract: dict
    discovery_hints: dict
    planning_not_needed: bool
    explicit_operation: dict
    job_monitors: dict
    adaptive_enabled: bool
    adaptive_plan: dict


def build(ports, saver):
    async def prepare(state):
        return await ports.prepare()

    async def model(state):
        return await ports.model(state)

    async def plan(state):
        return await ports.plan_adaptive(state)

    async def tools(state):
        # One operation per committed checkpoint. Stable IDs survive restart
        # and a receipt is replayed, never the external side effect itself.
        call, *remaining = state['pending']
        result = await ports.dispatch(state, call)
        if result.get('waiting'):
            return {'waiting': result['waiting'],'evidence':result.get('evidence',state['evidence'])}
        update={'waiting': None, 'pending': remaining,
                'messages': state['messages']+[result['message']],
                'evidence': result.get('evidence', state['evidence']),
                'query': result.get('query', state.get('query',''))}
        # An acknowledged asynchronous job may enqueue only a reviewed read
        # status call. Every poll has its own durable operation/receipt.
        if hasattr(ports,'followup'):
            update.update(await ports.followup({**state,**update},call,result))
        return update

    async def approval(state):
        # Resume values are deliberately ignored: only the persisted decision
        # read/claimed by dispatch authorizes any external mutation.
        interrupt(state['waiting'])
        return {'waiting': None}

    async def assess(state):
        return await ports.assess(state)

    async def finalize(state):
        await ports.finalize(state)
        return {}

    graph = StateGraph(State)
    for name, node in [('prepare',prepare),('model',model),('plan',plan),('tools',tools),
                       ('approval',approval),('assess',assess),('finalize',finalize)]:
        graph.add_node(name,node)
    graph.add_edge(START,'prepare')
    graph.add_conditional_edges('prepare',lambda s:'plan' if hasattr(ports,'initial_adaptive_plan') and ports.initial_adaptive_plan(s) else 'model',['plan','model'])
    def after_model(s):
        if hasattr(ports,'needs_adaptive_plan') and ports.needs_adaptive_plan(s):return 'plan'
        return 'tools' if s.get('pending') else 'assess'

    def after_tools(s):
        if s.get('waiting'):return 'approval'
        if s.get('pending'):return 'tools'
        if (s.get('adaptive_plan') or {}).get('state')=='active':return 'plan'
        return 'model'

    graph.add_conditional_edges('model',after_model,['plan','tools','assess'])
    graph.add_conditional_edges('plan',lambda s:'tools' if s.get('pending') else 'model' if s.get('planning_not_needed') else 'assess',
                                ['tools','model','assess'])
    def after_assess(s):
        if not (s.get('assessment') or {}).get('continue'):return 'finalize'
        if hasattr(ports,'needs_adaptive_plan') and ports.needs_adaptive_plan(s):return 'plan'
        return 'model'
    graph.add_conditional_edges('assess',after_assess,['plan','model','finalize'])
    graph.add_conditional_edges('tools',after_tools,['approval','tools','model','plan'])
    graph.add_edge('approval','tools')
    graph.add_edge('finalize',END)
    return graph.compile(checkpointer=saver,name='crew-engine-v2')
