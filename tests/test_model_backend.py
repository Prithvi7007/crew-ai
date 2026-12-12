import asyncio,json
from types import SimpleNamespace
import httpx,pytest
import model_backend as m

REQ=SimpleNamespace(model='fixture',context=65536,output_tokens=2048,think=True)
def collect(monkeypatch,events,**kwargs):
    calls=[];real=httpx.AsyncClient
    def handler(r):
        calls.append(json.loads(r.content));return httpx.Response(200,text='\n'.join(json.dumps(x) for x in events)+'\n')
    monkeypatch.setattr(m.httpx,'AsyncClient',lambda **kw:real(transport=httpx.MockTransport(handler)))
    async def go():return [x async for x in m.stream_turn('http://ollama',REQ,[{'role':'user','content':'hi'}],**kwargs)]
    return asyncio.run(go()),calls

def test_stream_adapter_preserves_settings_and_accumulates_usage(monkeypatch):
    out,calls=collect(monkeypatch,[{'message':{'content':'Hi '}},{'message':{'content':'there'},'done':True,'eval_count':3,'load_duration':10}])
    assert calls[0]['options']=={'num_ctx':65536,'num_predict':2048} and calls[0]['think'] is True
    assert 'tools' not in calls[0] and out[-1]['text']=='Hi there' and out[-1]['metrics']['eval_count']==3
    assert [x['type'] for x in out]==['delta','delta','model_result']

def test_tool_call_without_visible_text_is_valid(monkeypatch):
    tool={'function':{'name':'test','arguments':{'x':1}}}
    out,_=collect(monkeypatch,[{'message':{'tool_calls':[tool]},'done':True}],tools=[{'type':'function'}])
    assert out[-1]['tool_calls']==[tool]

@pytest.mark.parametrize('events,kind', [([{'message':{'content':'unfinished'}}], 'IncompleteModelStream'), ([{'message':{},'done':True}], 'NoVisibleOutput'), ([{'error':'offline'}], 'OllamaStreamError')])
def test_incomplete_empty_and_error_outputs_fail(monkeypatch,events,kind):
    with pytest.raises(m.ModelFailure) as error:collect(monkeypatch,events)
    assert error.value.kind==kind


def test_non_object_structured_memory_output_is_rejected(monkeypatch):
    async def stream(*args,**kwargs):
        yield {'type':'model_result','text':'[]','tool_calls':[],'metrics':{}}
    monkeypatch.setattr(m,'stream_turn',stream)
    with pytest.raises(ValueError):asyncio.run(m.complete_json('http://ollama',REQ,[],{},128))
