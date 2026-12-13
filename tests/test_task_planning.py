"""Model-authored planning contracts and real-graph mocked execution."""
import asyncio
import json
from types import SimpleNamespace
import pytest
import app as a
import model_backend
import python_tools
import task_planning
from test_research_api import research_client

def test_plan_validation_and_scope():
    schemas=[{'function':{'name':'run_python'}}]
    plan={'routing':{'mode':'auto'}}
    assert not task_planning.eligible(SimpleNamespace(content='Calculate 42'),plan,schemas)
    assert task_planning.eligible(SimpleNamespace(content='First calculate, then explain'),plan,schemas)
    assert not task_planning.eligible(SimpleNamespace(content='First calculate, then explain'),{'routing':{'mode':'off'}},schemas)
    raw={'steps':[{'action':'Calculate','tool':'run_python'},{'action':'Explain','tool':'none'}]}
    steps=task_planning.validate(raw,['run_python'],['run_python'])
    assert [s['id'] for s in steps]==[1,2]
    with pytest.raises(ValueError):task_planning.validate(raw,[],[])
    with pytest.raises(ValueError):task_planning.validate(raw,['run_python'],['github_read'])
    with pytest.raises(ValueError):task_planning.validate({'steps':[raw['steps'][0]]*2+raw['steps'][1:]},['run_python'],[])
    status=task_planning.progress({'steps':steps},['run_python'])
    assert [s['status'] for s in status['steps']]==['evidence_observed','not_tool_verified']

@pytest.mark.parametrize('valid',[True,False])
def test_complex_plan_and_safe_fallback(research_client,monkeypatch,valid):
    client,_=research_client
    monkeypatch.setattr(a,'lock',asyncio.Lock())
    planning=[];ran=[]
    async def ready():return True
    async def run(code,files):
        ran.append(code)
        return {'code':code,'stdout':'42','stderr':'','exit_code':0,'timed_out':False,'truncated':False,'artifacts':[]}
    async def stream(ollama,req,messages,**kwargs):
        schema=kwargs.get('format_schema')
        if schema and 'steps' in schema['properties']:
            planning.append(messages)
            assert not kwargs.get('tools')
            content=json.dumps({'steps':[{'action':'Compute','tool':'run_python' if valid else 'github_read'},{'action':'Explain','tool':'none'}]})
            yield {'type':'model_result','text':content,'tool_calls':[],'metrics':{},'done_reason':'stop'}
        elif schema:
            yield {'type':'model_result','text':'{"memories":[]}','tool_calls':[],'metrics':{},'done_reason':'stop'}
        elif not any(m['role']=='tool' for m in messages):
            yield {'type':'model_result','text':'','tool_calls':[{'function':{'name':'run_python','arguments':{'code':'print(42)'}}}],'metrics':{},'done_reason':'stop'}
        else:
            yield {'type':'delta','content':'Result 42.'}
            yield {'type':'model_result','text':'Result 42.','tool_calls':[],'metrics':{},'done_reason':'stop'}
    monkeypatch.setattr(python_tools,'ready',ready)
    monkeypatch.setattr(python_tools,'run',run)
    monkeypatch.setattr(model_backend,'stream_turn',stream)
    r=client.post('/api/chat',json={'model':'test','content':'First calculate the total, then explain the result','tool_mode':'auto','context':8192})
    events=[json.loads(line) for line in r.text.splitlines()]
    assert events[-1]['type']=='done',events
    assert len(planning)==1 and ran==['print(42)']
    saved=client.get('/api/conversations/'+events[-1]['conversation_id']).json()['messages'][-1]
    report=saved['evidence']['task_plan']
    assert report['status']==('evidence_available' if valid else 'fallback')
    if valid:assert report['steps'][0]['status']=='evidence_observed'
    else:assert report['steps']==[]
    assert saved['content']=='Result 42.'
