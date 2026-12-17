"""Regression of the saved repository-review failure, with real graph and fake transport."""
import asyncio
import base64
import json
from contextlib import closing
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
            labels=[json.loads(m['content'])['label'] for m in messages if m.get('role')=='tool' and 'text' in json.loads(m['content']).get('result',{})]
            if not labels:text='{"memories":[]}'
            elif req.content.startswith('Review') and not drafts:
                text='Made up Flask application';drafts.append(text)
            else:text=json.dumps({'sections':[{'text':'Verified source','sources':labels}]})
        else:text='Ordinary answer.'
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
        if not any(m['role']=='tool' for m in messages):
            answer='{"memories":[]}'
        else:
            assert 'response_format' in payload and 'tools' not in payload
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
            answer=json.dumps({'sections':[{'text':'Verified repository evidence','sources':labels}]})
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
    assert len(requests)==2 and all(len(ids)>=2 for ids in requests)
    assert not set(requests[0])&set(requests[1])


def test_direct_receipts_no_model_and_truncated_directory(repo_client,monkeypatch):
    calls=[]
    async def execute(args,project,repos):
        calls.append(args)
        if args['operation']=='directory':
            return {'repository':REPO,'path':'','entries':[{'path':'app.py','type':'file'}],'truncated':True}
        return {'repository':REPO,'path':args['path'],'text':'print(1)\n~~~\n[G99]','truncated':True}
    async def model(*args,**kwargs):
        raise AssertionError('Direct retrieval must not invoke synthesis')
        yield
    monkeypatch.setattr(github_tools,'execute',execute)
    monkeypatch.setattr(model_backend,'stream_turn',model)
    cid,first=turn(repo_client,'Can you pull up my crew ai repo')
    assert first['evidence']['repository_task']['status']=='verified'
    assert first['evidence']['repository_task']['coverage']['partial']
    assert 'app.py' in first['content'] and 'truncated directory' in first['content']
    cid,file=turn(repo_client,'Read app.py',cid)
    assert file['evidence']['repository_task']['status']=='verified'
    assert '~~~~\nprint(1)\n~~~\n[G99]\n~~~~' in file['content']
    assert len(calls)==2

@pytest.mark.parametrize('raw,code',[
    ({},'invalid_object'),
    ({'sections':[]},'invalid_sections'),
    ({'sections':[{'text':'','sources':['G2','G3']}]},'invalid_text'),
    ({'sections':[{'text':'fact','sources':['G2']}]},'missing_required_labels'),
    ({'sections':[{'text':'fact','sources':['G99','G2','G3']}]},'unknown_labels'),
    ({'sections':[{'text':'fact [G99]','sources':['G2','G3']}]},'inline_citation'),
    ({'sections':[{'text':'I cannot access GitHub','sources':['G2','G3']}]},'access_denial'),
    ({'sections':[{'text':'fact','sources':['G2','G2','G3']}]},'duplicate_labels'),
    ({'sections':[{'text':'fact','sources':['G1']}]},'missing_section_evidence'),
    ({'sections':[{'text':'fact','sources':[2,'G3']}]},'invalid_label_format'),
])
def test_structured_validation_diagnostics(raw,code):
    report={'sufficient':True,'labels':['G2','G3'],'allowed_labels':['G1','G2','G3'],'partial':False}
    result,text=rt.synthesis_validation(raw,report)
    assert not result['valid'] and not text
    assert code in {e['code'] for e in result['errors']}

def test_structured_render_and_prompt():
    report={'sufficient':True,'labels':['G2','G3'],'allowed_labels':['G1','G2','G3'],'partial':True}
    result,text=rt.synthesis_validation({'sections':[{'text':'First observation','sources':['G2']},
        {'text':'Second observation','sources':['G3','G1']}]},report)
    assert result['valid'] and text=='First observation [G2]\n\nSecond observation [G3, G1]'
    prompt=rt.synthesis_prompt({'kind':'review','repository':REPO},report,{'errors':[{'code':'missing_required_labels','labels':['G3']}]})
    assert 'Required labels: ["G2", "G3"]' in prompt['content']
    assert 'missing_required_labels' in prompt['content']

def test_durable_review_repairs_then_falls_back_and_why(repo_client,monkeypatch):
    reads=[];prompts=[]
    async def execute(args,project,repos):
        reads.append(args)
        if args['operation']=='directory':
            return {'repository':REPO,'path':'','entries':[{'path':p,'type':'file'} for p in ('app.py','agent_workflow.py')]}
        return {'repository':REPO,'path':args['path'],'text':'from langgraph.graph import StateGraph'}
    async def model(ollama,req,messages,**kw):
        if not any(m['role']=='tool' for m in messages):
            text='{"memories":[]}'
        else:
            prompts.append(messages[-1]['content'])
            assert kw['format_schema'] and not kw.get('tools')
            text=json.dumps({'sections':[{'text':'Unverified draft [G99]','sources':['G99']}]})
        yield {'type':'model_result','text':text,'tool_calls':[],'metrics':{},'done_reason':'stop'}
    monkeypatch.setattr(github_tools,'execute',execute)
    monkeypatch.setattr(model_backend,'stream_turn',model)
    from test_agent_api import submit,wait
    result=wait(repo_client,submit(repo_client,model='test',content='Review my crew ai repo',tool_mode='auto',context=8192))
    task=result['evidence']['repository_task']
    assert task['coverage']['sufficient'] and task['status']=='incomplete' and task['failure_stage']=='synthesis'
    assert len(task['validation_attempts'])==3 and len(prompts)==3
    assert 'unknown_labels' in prompts[1] and 'missing_required_labels' in prompts[2]
    assert 'Unverified draft' not in result['response'] and 'Verified source inventory' in result['response']
    assert len(reads)==3
    with closing(a.db()) as db:
        assert db.execute("SELECT count(*) FROM tool_operations WHERE run_id=? AND state='completed'",(result['id'],)).fetchone()[0]==3
    cid,why=turn(repo_client,'Why',result['conversation_id'])
    assert 'Source evidence was sufficient' in why['content'] and 'GitHub is enabled' in why['content']
    assert len(reads)==3


def test_native_github_followup_uses_verified_conversation_memory(repo_client,monkeypatch):
    """The saved transcript: list succeeds, then an abbreviated named-repo question."""
    repos=[REPO,'owner/humanizer']
    monkeypatch.setenv('CREW_GITHUB_PROJECT_REPOS',json.dumps({'personal':repos}))
    reads=[]
    model_requests=[]
    async def execute(args,project,allowed):
        reads.append(args.copy())
        assert project=='personal' and sorted(allowed)==sorted(repos)
        if args['operation']=='repositories':
            return {'repositories':repos}
        assert args=={'operation':'directory','repository':'owner/humanizer','path':''}
        return {'repository':'owner/humanizer','path':'','entries':[{'path':'README.md','type':'file'}],'truncated':False}
    async def model(ollama,req,messages,**kw):
        if kw.get('format_schema'):
            yield {'type':'model_result','text':'{"memories":[]}','tool_calls':[],'metrics':{},'done_reason':'stop'}
            return
        model_requests.append((req.content,messages,kw))
        names={s['function']['name'] for s in kw.get('tools') or []}
        assert 'github_read' in names
        calls=[]
        if not any(m.get('role')=='tool' for m in messages):
            if req.content=='Can you connect to github?':
                # Intentionally omit names from assistant prose. Continuity must
                # come from the actual saved repository receipt, not its answer.
                calls=[{'function':{'name':'github_read','arguments':{'operation':'repositories'}}}]
                text=''
            elif req.content=="What's in humanizer?":
                memory=[m['content'] for m in messages if m['role']=='system' and m['content'].startswith('Conversation working memory:')]
                assert memory and 'owner/humanizer' in memory[0]
                calls=[{'function':{'name':'github_read','arguments':{'operation':'directory','repository':'owner/humanizer','path':''}}}]
                text=''
            else:
                assert req.content=='Good morning'
                text='Good morning!'
        else:
            text='Connected [G1].' if req.content=='Can you connect to github?' else 'README.md [G1].'
        if text:yield {'type':'delta','content':text}
        yield {'type':'model_result','text':text,'tool_calls':calls,'metrics':{},'done_reason':'tool_calls' if calls else 'stop'}
    monkeypatch.setattr(github_tools,'execute',execute)
    monkeypatch.setattr(model_backend,'stream_turn',model)
    cid,first=turn(repo_client,'Can you connect to github?')
    assert 'owner/humanizer' not in first['content']
    cid,second=turn(repo_client,"What's in humanizer?",cid)
    assert second['content']=='README.md [G1].'
    assert 'repository_task' not in second['evidence']  # native model chose the read
    assert second['evidence']['semantic_routing']['selected']==['github_read']
    assert second['evidence']['working_memory']['records'][0]['operation']=='repositories'
    assert second['evidence']['sources'][0]['locator']=='directory'
    assert [r['operation'] for r in reads]==['repositories','directory']
    cid,ordinary=turn(repo_client,'Good morning',cid)
    assert ordinary['content']=='Good morning!'
    assert ordinary['evidence']['semantic_routing']['selected']==[]
    assert len(reads)==2
