"""Prompt-only compaction preserves protocol and complete saved receipts."""
import asyncio
import json
import app as a
import model_backend
import python_tools
import tool_context
from test_research_api import research_client

def test_compacts_text_without_mutating_metadata_or_protocol():
    original={'code':'print(42)','stdout':'start '+('é'*10000)+' final total 42',
        'stderr':'','exit_code':0,'timed_out':False,'artifacts':[{'name':'result.csv','size':10,'sha256':'a'*64}],
        'next_python_inputs':[{'path':'/work/input/generated-1-result.csv','size':10}]}
    messages=[{'role':'system','content':'instructions'},{'role':'user','content':'Calculate total'},
        {'role':'assistant','content':'','tool_calls':[{'function':{'name':'run_python','arguments':{'code':'print(42)'}}}]},
        {'role':'tool','tool_name':'run_python','content':json.dumps(original,ensure_ascii=False)}]
    result,stats=tool_context.fit(messages,[],4000,'Calculate total')
    assert stats['fits'] and stats['bytes_removed']>10000
    assert result[:3]==messages[:3]
    data=json.loads(result[-1]['content'])
    assert 'final total 42' in data['stdout']
    for key in ('artifacts','next_python_inputs','exit_code','timed_out'):
        assert data[key]==original[key]
    assert 'stdout' in data['context_compaction']['truncated_fields']
    assert json.loads(messages[-1]['content'])==original

def test_search_and_github_keep_source_identifiers():
    source={'label':'W1','url':'https://example.org','name':'Example','text':'irrelevant '*2000+' revenue 42'}
    github={'label':'G1','result':{'repository':'owner/repo','path':'main.py','sha':'b'*40,'text':'x'*20000}}
    messages=[{'role':'tool','tool_name':'search_web','content':json.dumps({'sources':[source],'warnings':[]})},
              {'role':'tool','tool_name':'github_read','content':json.dumps(github)}]
    result,stats=tool_context.fit(messages,[],4500,'revenue')
    assert stats['fits']
    web=json.loads(result[0]['content'])['sources'][0]
    git=json.loads(result[1]['content'])
    assert web['label']=='W1' and web['url']==source['url']
    assert git['label']=='G1' and git['result']['path']=='main.py'
    assert git['result']['sha']=='b'*40

def test_irreducible_budget_never_drops_history_or_calls():
    messages=[{'role':'user','content':'x'*9000},{'role':'tool','content':'{"error":"failed"}'}]
    result,stats=tool_context.fit(messages,[],1000,'query')
    assert result==messages and not stats['fits']

def test_graph_continues_after_large_python_result(research_client,monkeypatch):
    client,_=research_client
    monkeypatch.setattr(a,'lock',asyncio.Lock())
    full='large output '+('z'*50000)+'\\nTotal: 42'
    seen=[]
    async def ready():return True
    async def run(code,files):
        return {'code':code,'stdout':full,'stderr':'','exit_code':0,'timed_out':False,'truncated':False,'artifacts':[]}
    async def stream(ollama,req,messages,**kwargs):
        if kwargs.get('format_schema'):
            yield {'type':'model_result','text':'{"memories":[]}','tool_calls':[],'metrics':{},'done_reason':'stop'}
            return
        seen.append(messages)
        results=[m for m in messages if m['role']=='tool']
        if not results:
            yield {'type':'model_result','text':'','tool_calls':[{'function':{'name':'run_python','arguments':{'code':'print(42)'}}}],'metrics':{},'done_reason':'stop'}
        else:
            assert tool_context.request_size(messages,kwargs.get('tools') or [])<=(req.context-req.output_tokens)*3
            assert 'Total: 42' in results[-1]['content']
            assert 'context_compaction' in results[-1]['content']
            yield {'type':'delta','content':'Verified total: 42.'}
            yield {'type':'model_result','text':'Verified total: 42.','tool_calls':[],'metrics':{},'done_reason':'stop'}
    monkeypatch.setattr(python_tools,'ready',ready)
    monkeypatch.setattr(python_tools,'run',run)
    monkeypatch.setattr(model_backend,'stream_turn',stream)
    r=client.post('/api/chat',json={'model':'test','content':'Calculate the total','tool_mode':'auto','context':4096})
    out=[json.loads(line) for line in r.text.splitlines()]
    assert out[-1]['type']=='done',out
    assert len(seen)==2
    assert any(e['type']=='context_compaction' for e in out)
    saved=client.get('/api/conversations/'+out[-1]['conversation_id']).json()['messages'][-1]
    assert saved['content']=='Verified total: 42.'
    assert saved['evidence']['python'][0]['stdout']==full
    assert saved['evidence']['context_compaction']['total_bytes_removed']>40000
