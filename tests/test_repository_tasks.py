"""Regression of the saved repository-review failure, with real graph and fake transport."""
import asyncio
import base64
import json
import pytest
import httpx
import app as a
import github_tools
import model_backend
import repository_tasks as rt
from test_research_api import research_client

REPO='owner/crew-ai'

def tool(label, result):
    return {'role':'tool','tool_name':'github_read','content':json.dumps({'label':label,'result':result})}

def test_contract_and_context():
    prior={'operation':'directory','repository':REPO}
    assert rt.task("Review it's functionality",prior,[REPO])['kind']=='review'
    assert rt.task('Dig into the langgraph tool execution',prior,[REPO])['repository']==REPO
    assert rt.task('Read agent_workflow.py',prior,[REPO])=={'kind':'file','repository':REPO,'path':'agent_workflow.py'}
    assert rt.task('Review owner/ungranted',prior,[REPO])['repository']=='owner/ungranted'
    assert rt.task('Review owner/first and owner/second',prior,[REPO])['repository'] is None
    assert rt.task('Review how crew ai works',None,[REPO]) is None
    assert rt.task('Can you pull up my crew ai repo',None,[REPO])=={'kind':'directory','repository':REPO}
    assert rt.task('What is the weather?',prior,[REPO]) is None
    assert rt.task("Don't use GitHub; review its functionality",prior,[REPO]) is None
    assert rt.task('Why',{'status':'incomplete','repository':REPO},[REPO])['kind']=='diagnostic'

def test_evidence_coverage_and_recovery():
    task=rt.task('Dig into the langgraph execution',{'repository':REPO},[REPO])
    directory=tool('G1',{'repository':REPO,'path':'','entries':[
        {'path':'app.py','type':'file'},{'path':'agent_workflow.py','type':'file'},{'path':'agent_control.py','type':'file'}]})
    assert not rt.coverage(task,[directory])['sufficient']
    assert rt.next_read(task,[directory],[REPO])['path'] in ('agent_workflow.py','agent_control.py')
    first=tool('G2',{'repository':REPO,'path':'agent_workflow.py','text':'from langgraph.graph import StateGraph','truncated':True})
    other=tool('G3',{'repository':'owner/other','path':'agent_control.py','text':'unrelated'})
    assert not rt.coverage(task,[directory,first,other])['sufficient']
    duplicate=tool('G4',{'repository':REPO,'path':'agent_workflow.py','text':'same'})
    assert not rt.coverage(task,[directory,first,duplicate])['sufficient']
    second=tool('G5',{'repository':REPO,'path':'agent_control.py','text':'def required_tools(): pass'})
    report=rt.coverage(task,[directory,first,second])
    assert report['sufficient'] and report['partial']
    assert rt.validate_answer('Directory [G1]. Workflow and control [G2, G5].',report)
    assert not rt.validate_answer('Workflow and control [G2, G5]. I have no GitHub access.',report)
    assert not rt.validate_answer('Workflow and control [G2, G5] [G99].',report)
    assert not rt.validate_answer('Flask application [G1].',report)
    assert rt.next_read(task,[directory,first,second],[REPO]) is None
    assert rt.next_read(task,[],['owner/other']) is None
    attempted={'role':'assistant','tool_calls':[{'function':{'name':'github_read','arguments':{'operation':'file','repository':REPO,'path':'agent_workflow.py'}}}]}
    assert rt.next_read(task,[directory,attempted],[REPO])['path']!='agent_workflow.py'

@pytest.fixture
def repo_client(research_client,monkeypatch):
    client,_=research_client
    monkeypatch.setattr(a,'lock',asyncio.Lock())
    monkeypatch.setenv('CREW_GITHUB_READ_TOKEN','fixture-token')
    monkeypatch.setenv('CREW_GITHUB_PROJECT_REPOS',json.dumps({'personal':[REPO]}))
    assert client.patch('/api/projects/personal',json={'settings':{'plugins':['github'],'memory_mode':'explicit'}}).status_code==200
    return client

def turn(client,text,cid=None,**kw):
    payload={'model':'test','content':text,'context':8192,'tool_mode':'auto',**kw}
    if cid:payload['conversation_id']=cid
    response=client.post('/api/chat',json=payload)
    assert response.status_code==200,response.text
    events=[json.loads(line) for line in response.text.splitlines()]
    assert events[-1]['type']=='done',events
    cid=events[-1]['conversation_id']
    saved=client.get('/api/conversations/'+cid).json()['messages'][-1]
    answer=''.join(e['content'] for e in events if e['type']=='delta')
    assert saved['content']==answer
    return cid,saved

def test_transcript_review_uses_source_not_filenames(repo_client,monkeypatch):
    reads=[];drafts=[]
    async def execute(args,project,repos):
        reads.append(args.copy())
        assert project=='personal' and repos==[REPO]
        if args['operation']=='directory':
            return {'repository':REPO,'path':'','entries':[{'path':p,'type':'file'} for p in ('app.py','agent_workflow.py','agent_control.py','execution_policy.py')],'truncated':False}
        assert args['operation']=='file'
        return {'repository':REPO,'path':args['path'],'text':'from fastapi import FastAPI\nfrom langgraph.graph import StateGraph','truncated':False}
    async def model(ollama,req,messages,**kw):
        if kw.get('format_schema'):
            yield {'type':'model_result','text':'{"memories":[]}','tool_calls':[],'metrics':{},'done_reason':'stop'}
            return
        labels=[json.loads(m['content'])['label'] for m in messages if m.get('role')=='tool' and 'label' in json.loads(m['content']) and ('text' in json.loads(m['content']).get('result',{}) or req.content.startswith('Can you pull'))]
        if req.content.startswith('Review') and not drafts:
            text='Made up Flask application';drafts.append(text)
        else:text='Verified source '+ ' '.join('['+x+']' for x in labels) if labels else 'Ordinary answer.'
        yield {'type':'delta','content':text}
        yield {'type':'model_result','text':text,'tool_calls':[],'metrics':{},'done_reason':'stop'}
    monkeypatch.setattr(github_tools,'execute',execute)
    monkeypatch.setattr(model_backend,'stream_turn',model)
    cid,first=turn(repo_client,'Can you pull up my crew ai repo')
    assert first['evidence']['repository_task']['status']=='verified'
    cid,review=turn(repo_client,"Review it's functionality",cid)
    assert review['evidence']['repository_task']['status']=='verified'
    assert len(review['evidence']['repository_task']['coverage']['files'])>=2
    assert review['evidence']['controller']['replans']==1
    assert 'Flask' not in review['content']
    before=len(reads)
    cid,deep=turn(repo_client,'Dig into the langgraph tool execution',cid)
    assert deep['evidence']['repository_task']['status']=='verified'
    assert any('agent_' in x['path'] for x in reads[before:] if x['operation']=='file')
    before=len(reads)
    cid,ordinary=turn(repo_client,'What is 2 + 2?',cid)
    assert len(reads)==before and not ordinary['evidence']['sources']

def test_failed_read_recovery_and_why(repo_client,monkeypatch):
    reads=[]
    async def execute(args,project,repos):
        reads.append(args.copy())
        if args['operation']=='directory':
            return {'repository':REPO,'path':'','entries':[{'path':p,'type':'file'} for p in ('app.py','agent_workflow.py','agent_control.py')]}
        return {'error':'Fixture source unavailable'}
    async def model(*args,**kwargs):
        yield {'type':'model_result','text':'I have no GitHub access','tool_calls':[],'metrics':{},'done_reason':'stop'}
    monkeypatch.setattr(github_tools,'execute',execute)
    monkeypatch.setattr(model_backend,'stream_turn',model)
    cid,failed=turn(repo_client,'Review my crew ai repo')
    assert failed['evidence']['repository_task']['status']=='incomplete'
    assert 'Unable to verify' in failed['content']
    assert 'I have no GitHub access' not in failed['content']
    assert len(reads)>=2 and len({(x['operation'],x.get('path')) for x in reads})==len(reads)
    before=len(reads)
    cid,why=turn(repo_client,'Why',cid)
    assert 'GitHub is enabled' in why['content']
    assert len(reads)==before
    assert repo_client.patch('/api/projects/personal',json={'settings':{'plugins':[]}}).status_code==200
    response=repo_client.post('/api/chat',json={'model':'test','content':'Dig into the langgraph execution','conversation_id':cid,'tool_mode':'auto'})
    assert response.status_code==403

def test_planned_call_identity_is_stable_and_scoped():
    args={'operation':'file','repository':REPO,'path':'agent_workflow.py'}
    first=rt.planned_call('run-a',1,args)
    assert first==rt.planned_call('run-a',1,dict(reversed(list(args.items()))))
    assert first['id'].startswith('call_crew_') and first['type']=='function'
    assert first['function']=={'name':'github_read','arguments':args}
    assert len({first['id'],rt.planned_call('run-b',1,args)['id'],
                rt.planned_call('run-a',2,args)['id'],
                rt.planned_call('run-a',1,{**args,'path':'app.py'})['id']})==4

def test_repository_graph_uses_real_betelgeuse_adapter(repo_client,monkeypatch):
    # Mock only HTTP and GitHub I/O, not graph, stream_turn, payload or converter.
    from test_betelgeuse_backend import REAL_CLIENT, MODEL, chunk
    requests=[];reads=[]
    monkeypatch.setenv('CREW_INFERENCE_PROVIDER','betelgeuse')
    monkeypatch.setenv('BETELGEUSE_URL','http://127.0.0.1:18080')
    monkeypatch.delenv('BETELGEUSE_MODEL_FILENAME',raising=False)
    async def execute(args,project,repos):
        reads.append(args.copy())
        assert project=='personal' and repos==[REPO]
        if args['operation']=='directory':
            return {'repository':REPO,'path':'','entries':[{'path':p,'type':'file'} for p in ('app.py','agent_workflow.py','agent_control.py','execution_policy.py')]}
        return {'repository':REPO,'path':args['path'],'text':'from langgraph.graph import StateGraph','truncated':False}
    def handler(request):
        if request.url.path=='/v1/models':
            return httpx.Response(200,json={'data':[{'id':MODEL}]})
        if request.url.path=='/props':
            return httpx.Response(200,json={'default_generation_settings':{'n_ctx':262144}})
        assert request.url.path=='/v1/chat/completions'
        payload=json.loads(request.content)
        messages=payload['messages']
        if 'response_format' in payload:
            answer='{"memories":[]}'
        else:
            pending=[];ids=[];labels=[]
            for message in messages:
                if message.get('tool_calls'):
                    assert not pending
                    for call in message['tool_calls']:
                        assert call['type']=='function' and call['function']['name']=='github_read'
                        assert call['id'].startswith('call_crew_')
                        assert json.loads(call['function']['arguments'])['repository']==REPO
                        pending.append(call['id']);ids.append(call['id'])
                elif message['role']=='tool':
                    assert pending and message['tool_call_id']==pending.pop(0)
                    labels.append(json.loads(message['content'])['label'])
            assert not pending and ids and len(ids)==len(set(ids))
            requests.append(ids)
            answer='Verified repository evidence '+' '.join('['+label+']' for label in labels)
        data='data: '+json.dumps(chunk({'content':answer},'stop'))+'\n\ndata: [DONE]\n\n'
        return httpx.Response(200,text=data,headers={'Content-Type':'text/event-stream'})
    monkeypatch.setattr(github_tools,'execute',execute)
    monkeypatch.setattr(httpx,'AsyncClient',lambda *args,**kwargs: REAL_CLIENT(transport=httpx.MockTransport(handler)))
    cid,first=turn(repo_client,'Can you pull up my crew ai repo',model='qwen4:latest')
    assert first['evidence']['repository_task']['status']=='verified'
    cid,review=turn(repo_client,"Review it's functionality",cid,model='qwen4:latest')
    assert review['evidence']['repository_task']['status']=='verified'
    assert len(review['evidence']['repository_task']['coverage']['files'])>=2
    cid,deep=turn(repo_client,'Dig into the langgraph tool execution',cid,model='qwen4:latest')
    assert deep['evidence']['repository_task']['status']=='verified'
    assert len(requests)>=3 and len(requests[1])>=2 and len(requests[2])>=2
    assert not set(requests[0])&set(requests[1])
    assert not set(requests[1])&set(requests[2])
