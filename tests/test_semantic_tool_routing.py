"""Native semantic choice within a frozen, permission-bounded candidate scope."""
import asyncio
import json
from types import SimpleNamespace
import app as a
import model_backend
import python_tools
import tool_routing
import research_chat
from test_research_api import research_client

def candidate(text,enabled=('python','github','web'),mode='auto',**kwargs):
    req=SimpleNamespace(content=text,tool_mode=mode,python=False,web_search=False,github=False,**kwargs)
    route=tool_routing.route(req,enabled)
    return tool_routing.semantic_candidates(req,enabled,route)

def test_candidate_scope_and_consent():
    both=['run_python','github_read','search_web']
    assert candidate('Estimate next quarter revenue')==both
    assert candidate('Estimate next quarter revenue',enabled=[])==[]
    assert candidate('Estimate next quarter revenue',mode='off')==[]
    assert candidate('Estimate next quarter revenue',mode='manual')==[]
    assert candidate('Estimate next quarter revenue without Python')==['github_read','search_web']
    assert candidate('Hello')==both
    assert candidate('How to forecast revenue')==both
    assert candidate('Why is our build failing?')==both
    assert candidate('Why is our build failing without GitHub?')==['run_python','search_web']
    assert candidate('Latest news about interest rates')==both # discovery is independent of topic
    assert candidate('Calculate the total')==['github_read','search_web'] # Python already selected
    assert candidate('Tell me more',file_ids=['f'])==both
    assert candidate("Don't use tools")==[]
    assert candidate('Hello',enabled=['python'])==['run_python']
    assert candidate('Hello',enabled=['github'])==['github_read']


def test_schema_is_optional_and_granted():
    req=SimpleNamespace(python=False,web_search=False)
    plan={'enabled':['python'],'plugins':[],'routing':{'semantic_candidates':['run_python']}}
    assert research_chat.tool_schemas(req,plan)==[python_tools.TOOL]
    assert research_chat.tool_schemas(req,{**plan,'enabled':[]})==[]

def test_model_can_choose_or_skip_candidate(research_client,monkeypatch):
    client,_=research_client
    monkeypatch.setattr(a,'lock',asyncio.Lock())
    ran=[]; seen=[]
    async def ready():return True
    async def run(code,files):
        ran.append(code)
        return {'code':code,'stdout':'42','stderr':'','exit_code':0,'timed_out':False,'truncated':False,'artifacts':[]}
    async def stream(ollama,req,messages,**kwargs):
        if kwargs.get('format_schema'):
            yield {'type':'model_result','text':'{"memories":[]}','tool_calls':[],'metrics':{},'done_reason':'stop'}
            return
        seen.append([x['function']['name'] for x in kwargs.get('tools') or []])
        if req.content.startswith('Estimate') and not any(m['role']=='tool' for m in messages):
            yield {'type':'model_result','text':'','tool_calls':[{'function':{'name':'run_python','arguments':{'code':'print(42)'}}}],'metrics':{},'done_reason':'stop'}
        else:
            yield {'type':'delta','content':'Result.'}
            yield {'type':'model_result','text':'Result.','tool_calls':[],'metrics':{},'done_reason':'stop'}
    monkeypatch.setattr(python_tools,'ready',ready)
    monkeypatch.setattr(python_tools,'run',run)
    monkeypatch.setattr(model_backend,'stream_turn',stream)
    for text,selected in [('Estimate next quarter revenue',['run_python']),('Compare two forecasting approaches',[])]:
        r=client.post('/api/chat',json={'model':'test','content':text,'tool_mode':'auto','context':8192})
        out=[json.loads(line) for line in r.text.splitlines()]
        assert out[-1]['type']=='done',out
        saved=client.get('/api/conversations/'+out[-1]['conversation_id']).json()['messages'][-1]
        assert saved['evidence']['semantic_routing']=={'candidates':['run_python','search_web'],'selected':selected}
    assert ran==['print(42)']
    assert seen==[['run_python','search_web'],['run_python','search_web'],['run_python','search_web']]
