"""Release policy regressions: bounded continuation and matching artifact caps."""
import json
import pytest
import app as a
import model_backend
from artifact_policy import artifact_limit
from test_research_api import research_client


def test_artifact_limit_default_and_explicit_bounds(monkeypatch):
    monkeypatch.delenv('CREW_PYTHON_ARTIFACT_BYTES',raising=False)
    assert artifact_limit()==4*1024*1024
    monkeypatch.setenv('CREW_PYTHON_ARTIFACT_BYTES',str(8*1024*1024))
    assert artifact_limit()==8*1024*1024
    monkeypatch.setenv('CREW_PYTHON_ARTIFACT_BYTES',str(9*1024*1024))
    with pytest.raises(ValueError):artifact_limit()


@pytest.mark.parametrize('mode,expected_count,expected_notice',[('auto',2,False),('manual',1,True)])
def test_capped_generation_continues_only_in_auto(research_client,monkeypatch,mode,expected_count,expected_notice):
    client,_=research_client
    calls=[]
    async def metadata(model):return {'model_context_limit':8192}
    monkeypatch.setattr(a.app.state.developer_tasks,'model_info',metadata)
    async def stream(ollama,req,messages,*,tools=None,output_tokens=None,format_schema=None,think=None,on_progress=None):
        if format_schema:
            yield {'type':'model_result','text':'{"memories":[]}','tool_calls':[],'metrics':{},'done_reason':'stop'}
            return
        calls.append(messages)
        content='Part one. ' if len(calls)==1 else 'Part two.'
        yield {'type':'delta','content':content}
        yield {'type':'model_result','text':content,'tool_calls':[],'metrics':{},'done_reason':'length' if len(calls)==1 else 'stop'}
    monkeypatch.setattr(model_backend,'stream_turn',stream)
    response=client.post('/api/chat',json={'model':'test','content':'Explain a topic','execution_engine':'graph','generation_mode':mode,'context':8192})
    assert response.status_code==200,response.text
    events=[json.loads(line) for line in response.text.splitlines()]
    assert events[-1]['type']=='done',events
    assert len(calls)==expected_count
    answer=''.join(x['content'] for x in events if x['type']=='delta')
    assert ('available output or context limit' in answer)==expected_notice
    if mode=='auto':
        assert answer=='Part one. Part two.'
        assert calls[1][-1]['content'].startswith('Continue exactly')
    saved=client.get('/api/conversations/'+events[-1]['conversation_id']).json()['messages'][-1]
    assert saved['content']==answer
