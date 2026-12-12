"""Exercise the native PDF tool and verify bounded, data-only arguments."""
import base64
import json
import pytest
import native_pdf
import model_backend
import python_tools
from test_artifact_contract import artifact,pdf,result
from test_research_api import research_client

DATA={'title':'Colorado four-day itinerary','sections':[
    {'heading':'Day 1: Denver','paragraphs':['Red Rocks & Evergreen Lake.']},
    {'heading':'Day 2: Boulder','paragraphs':['Explore the trails.']},
    {'heading':'Day 3: Breckenridge','paragraphs':['Mountain views.']},
    {'heading':'Day 4: Colorado Springs','paragraphs':['Garden of the Gods.']},
]}

@pytest.mark.parametrize('invalid',[{}, {'title':'x','sections':[]},
    {'title':'x','sections':[{'heading':'a','paragraphs':['x'*3001]}]},
    {'title':'x','sections':[{'heading':'a','paragraphs':['a'],'code':'bad'}]}])
def test_argument_limits(invalid):
    with pytest.raises(ValueError):native_pdf.code(invalid)

def test_payload_is_literal_not_executable():
    import ast
    data={'title':'../unsafe <x>','sections':[{'heading':'Test','paragraphs':["'); raise Exception('injected') # <img src='file:///secret'/>"]}]}
    source=native_pdf.code(data)
    tree=ast.parse(source)
    assert isinstance(tree.body[1],ast.Assign)
    assert ast.literal_eval(tree.body[1].value.args[0])==json.dumps(data,ensure_ascii=True)
    assert ast.literal_eval(tree.body[2].value)=='unsafe-x.pdf'

def test_native_graph_repair_resets_failed_code_context(research_client,monkeypatch):
    client,_=research_client
    attempts=[]
    async def ready():return True
    async def run(code,files):
        attempts.append(code)
        if len(attempts)==1:
            return {**result(code,exit_code=1),'stderr':'KeyError: 0\n'+'trace '*3000}
        assert 'from reportlab.platypus import SimpleDocTemplate' in code
        assert 'Day 4: Colorado Springs' in code
        assert not files
        return result(code,[artifact('colorado-four-day-itinerary.pdf',pdf())])
    async def stream(ollama,req,messages,*,tools=None,output_tokens=None,format_schema=None,think=None):
        if format_schema:
            yield {'type':'model_result','text':'{"memories":[]}','tool_calls':[],'metrics':{},'done_reason':'stop'}
            return
        assert 'render_pdf' in [t['function']['name'] for t in tools]
        if not attempts:
            call={'function':{'name':'run_python','arguments':{'code':'# failed layout\n'+'x'*3500}}}
        else:
            assert 'failed layout' not in json.dumps(messages)
            assert 'previous PDF attempt' in messages[-1]['content']
            assert 'four day' in json.dumps(messages)
            call={'function':{'name':'render_pdf','arguments':DATA}}
        yield {'type':'model_result','text':'','tool_calls':[call],'metrics':{},'done_reason':'stop'}
    monkeypatch.setattr(python_tools,'ready',ready)
    monkeypatch.setattr(python_tools,'run',run)
    monkeypatch.setattr(model_backend,'stream_turn',stream)
    response=client.post('/api/chat',json={'model':'test','content':'Create a four day itinerary and make a PDF','execution_engine':'graph','tool_mode':'auto','context':8192})
    assert response.status_code==200,response.text
    events=[json.loads(line) for line in response.text.splitlines()]
    assert events[-1]['type']=='done',events
    assert len(attempts)==2
    saved=client.get('/api/conversations/'+events[-1]['conversation_id']).json()['messages'][-1]
    assert saved['evidence']['python'][-1]['renderer']=='native-pdf-v1'
    assert saved['evidence']['python'][-1]['artifacts'][0]['verified_document']
    assert 'Created and structurally verified' in saved['content']
