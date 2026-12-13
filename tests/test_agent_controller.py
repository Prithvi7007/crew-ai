"""Controller regression tests using the real foreground graph and a fake model."""
import asyncio
import json
import app as a
import agent_control
import model_backend
import python_tools
from test_research_api import research_client

def test_required_tools_never_expand_permissions():
    plan={'routing':{'mode':'auto','auto_python':True,'github':True},'github_repos':['owner/repo']}
    schemas=[{'function':{'name':'run_python'}}]
    assert agent_control.required_tools(plan,schemas,[])==['run_python']
    assert agent_control.required_tools(plan,[],[])==[]
    assert agent_control.required_tools(plan,schemas,['pdf'])==[]
    assert agent_control.required_tools({**plan,'routing':{'mode':'off'}},schemas,[])==[]

def test_unverified_draft_replans_and_is_never_streamed(research_client,monkeypatch):
    client,_=research_client
    monkeypatch.setattr(a,'lock',asyncio.Lock())
    calls=[]; executions=[]
    async def ready():return True
    async def run(code,files):
        executions.append(code)
        return {'code':code,'stdout':'42','stderr':'','exit_code':0,'timed_out':False,'truncated':False,'artifacts':[]}
    async def stream(*args,**kwargs):
        if kwargs.get('format_schema'):
            yield {'type':'model_result','text':'{"memories":[]}','tool_calls':[],'metrics':{},'done_reason':'stop'}
            return
        calls.append(args[2])
        n=len(calls)
        text='Invented answer 99' if n==1 else '' if n==2 else 'Verified result 42'
        tools=[{'function':{'name':'run_python','arguments':{'code':'print(42)'}}}] if n==2 else []
        if text:yield {'type':'delta','content':text}
        yield {'type':'model_result','text':text,'tool_calls':tools,'metrics':{},'done_reason':'stop'}
    monkeypatch.setattr(python_tools,'ready',ready)
    monkeypatch.setattr(python_tools,'run',run)
    monkeypatch.setattr(model_backend,'stream_turn',stream)
    r=client.post('/api/chat',json={'model':'test','content':'Calculate the total','tool_mode':'auto'})
    out=[json.loads(line) for line in r.text.splitlines()]
    assert out[-1]['type']=='done',out
    assert executions==['print(42)'] and len(calls)==3
    answer=''.join(e['content'] for e in out if e['type']=='delta')
    assert answer=='Verified result 42'
    saved=client.get('/api/conversations/'+out[-1]['conversation_id']).json()['messages'][-1]
    assert saved['content']==answer
    assert saved['evidence']['controller']['status']=='verified'
    assert saved['evidence']['controller']['replans']==1

def test_controller_stops_after_one_replan_without_fabricating_result(research_client,monkeypatch):
    client,_=research_client
    monkeypatch.setattr(a,'lock',asyncio.Lock())
    calls=[]
    async def ready():return True
    async def stream(*args,**kwargs):
        if kwargs.get('format_schema'):
            yield {'type':'model_result','text':'{"memories":[]}','tool_calls':[],'metrics':{},'done_reason':'stop'}
            return
        calls.append(1)
        yield {'type':'delta','content':'Made up result'}
        yield {'type':'model_result','text':'Made up result','tool_calls':[],'metrics':{},'done_reason':'stop'}
    monkeypatch.setattr(python_tools,'ready',ready)
    monkeypatch.setattr(model_backend,'stream_turn',stream)
    r=client.post('/api/chat',json={'model':'test','content':'Calculate the total','tool_mode':'auto'})
    out=[json.loads(line) for line in r.text.splitlines()]
    assert out[-1]['type']=='done',out
    assert len(calls)==2
    answer=''.join(e['content'] for e in out if e['type']=='delta')
    assert 'Unable to verify' in answer and 'Made up result' not in answer
    assert out[-1]['metrics']['done_reason']=='unverified_execution'
