"""Regression for mixed conversation: model chooses tools; receipts govern final answers."""
import asyncio,json
import app as a
import model_backend
import research_chat
from test_research_api import research_client

def test_auto_web_result_cannot_be_replaced_with_a_capability_denial(research_client,monkeypatch):
    client,_=research_client
    monkeypatch.setattr(a,'lock',asyncio.Lock())
    queries=[];rounds=[]
    async def find(endpoint,query):
        queries.append(query)
        return [{'kind':'web','name':'Official forecast','url':'https://example.org',
                 'locator':'search excerpt','text':'Orlando: low 52 F.','retrieved':'fixture'}]
    async def stream(ollama,req,messages,**kwargs):
        names=[t['function']['name'] for t in kwargs.get('tools') or []]
        rounds.append(names)
        if req.content=='Hello':
            text='Hello!'
        elif not names:
            text='Orlando has a forecast low of 52 F [W1].'
        elif not any(m.get('tool_name')=='search_web' for m in messages):
            assert 'search_web' in names
            yield {'type':'model_result','text':'','tool_calls':[{'function':{
                'name':'search_web','arguments':{'query':'Orlando weather'}}}],'metrics':{},'done_reason':'stop'}
            return
        else:
            text="I don't have access to web search."
        yield {'type':'delta','content':text}
        yield {'type':'model_result','text':text,'tool_calls':[],'metrics':{},'done_reason':'stop'}
    monkeypatch.setattr(research_chat,'search',find)
    monkeypatch.setattr(model_backend,'stream_turn',stream)
    response=client.post('/api/chat',json={'model':'test','content':'What is the weather today in Orlando?',
                         'tool_mode':'auto','context':8192})
    events=[json.loads(x) for x in response.text.splitlines()]
    assert events[-1]['type']=='done',events
    text=''.join(x['content'] for x in events if x['type']=='delta')
    assert '52 F [W1]' in text and "don't have access" not in text
    cid=events[-1]['conversation_id']
    result=client.get('/api/conversations/'+cid).json()['messages'][-1]
    assert result['content']==text
    assert result['evidence']['semantic_routing']['selected']==['search_web']
    assert queries==['Orlando weather']
    assert rounds[-1]==[] # correction must not re-dispatch
    response=client.post('/api/chat',json={'model':'test','content':'Hello','conversation_id':cid,
                         'tool_mode':'auto','context':8192})
    assert json.loads(response.text.splitlines()[-1])['type']=='done'
    assert queries==['Orlando weather']

def test_installed_plugin_is_discoverable_and_executable_without_core_routing(research_client,monkeypatch):
    import plugin_registry,python_tools
    client,_=research_client
    monkeypatch.setattr(a,'lock',asyncio.Lock())
    manifest={'id':'inventory','version':'1.0.0','name':'Inventory','description':'Count stock',
              'parameters':{'type':'object','properties':{'sku':{'type':'string'}},'required':['sku'],'additionalProperties':False},
              'code':'print("inventory: 7")'}
    installed=client.post('/api/plugins',json=manifest).json()
    name=plugin_registry.tool_name(installed)
    assert client.patch('/api/projects/personal',json={'settings':{'plugins':[installed['key']]}}).status_code==200
    ran=[]
    async def ready():return True
    async def run(code,files):
        ran.append((code,json.loads(files[-1]['data'])))
        return {'code':code,'stdout':'inventory: 7','stderr':'','exit_code':0,'timed_out':False,'truncated':False,'artifacts':[]}
    async def stream(ollama,req,messages,**kwargs):
        names=[t['function']['name'] for t in kwargs.get('tools') or []]
        if not any(m.get('tool_name')==name for m in messages):
            assert names==[name]
            yield {'type':'model_result','text':'','tool_calls':[{'function':{'name':name,'arguments':{'sku':'A'}}}],'metrics':{},'done_reason':'stop'}
        else:
            yield {'type':'delta','content':'7 units.'}
            yield {'type':'model_result','text':'7 units.','tool_calls':[],'metrics':{},'done_reason':'stop'}
    monkeypatch.setattr(python_tools,'ready',ready);monkeypatch.setattr(python_tools,'run',run)
    monkeypatch.setattr(model_backend,'stream_turn',stream)
    response=client.post('/api/chat',json={'model':'test','content':'How many A units do we have?','tool_mode':'auto','context':8192})
    events=[json.loads(x) for x in response.text.splitlines()]
    assert events[-1]['type']=='done',events
    assert ran==[(manifest['code'],{'sku':'A'})]
    result=client.get('/api/conversations/'+events[-1]['conversation_id']).json()['messages'][-1]
    assert result['evidence']['runtime_receipts']==[{'tool':name,'status':'verified','source_labels':[]}]
    assert result['evidence']['semantic_routing']['selected']==[name]

def test_explicit_search_receipt_is_reused_without_duplicate_retrieval(research_client,monkeypatch):
    client,_=research_client
    monkeypatch.setattr(a,'lock',asyncio.Lock())
    calls=[]
    async def find(endpoint,query):
        calls.append(query)
        return [{'kind':'web','name':'Forecast','url':'https://example.org','locator':'search excerpt',
                 'text':'Low of 52 F.','retrieved':'fixture'}]
    async def stream(ollama,req,messages,**kwargs):
        text="No web access." if kwargs.get('tools') else 'Low of 52 F [W1].'
        yield {'type':'delta','content':text}
        yield {'type':'model_result','text':text,'tool_calls':[],'metrics':{},'done_reason':'stop'}
    monkeypatch.setattr(research_chat,'search',find)
    monkeypatch.setattr(model_backend,'stream_turn',stream)
    prompt='Search the web for Orlando weather today'
    response=client.post('/api/chat',json={'model':'test','content':prompt,'tool_mode':'auto','context':8192})
    out=[json.loads(x) for x in response.text.splitlines()]
    assert out[-1]['type']=='done',out
    assert ''.join(x['content'] for x in out if x['type']=='delta')=='Low of 52 F [W1].'
    assert calls==[prompt]
