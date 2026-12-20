import asyncio,json
from contextlib import closing
import httpx,pytest
from fastapi.testclient import TestClient
import app as a

@pytest.fixture
def client(tmp_path,monkeypatch):
    monkeypatch.setattr(a,'DB',tmp_path/'chat.db');monkeypatch.setattr(a,'PASSWORD','test-password-long-enough');a.lock=asyncio.Lock()
    calls=[];real=httpx.AsyncClient;mode={'quote':'I prefer concise bullet points.'}
    def provider(req):
        if req.url.path=='/api/tags':return httpx.Response(200,json={'models':[{'name':'fixture'}]})
        body=json.loads(req.content);calls.append(body)
        if 'format' in body:
            if 'summary' in body['format']['properties']:content=json.dumps({'summary':'Earlier decision: use weekly attendance as the target.'})
            else:content=json.dumps({'memories':[{'key':'answer_style','quote':mode['quote']}]})
        else:content='A clear answer.'
        return httpx.Response(200,text=json.dumps({'message':{'content':content},'done':True,'eval_count':4})+'\n')
    monkeypatch.setattr(a.httpx,'AsyncClient',lambda *args,**kwargs:real(transport=httpx.MockTransport(provider)))
    with TestClient(a.app) as c:
        c.auth=(a.USERNAME,a.PASSWORD);yield c,calls,mode
    assert not a.lock.locked()

def events(c,**body):
    r=c.post('/api/chat',json={'model':'fixture','execution_engine':'legacy',**body});assert r.status_code==200,r.text
    return [json.loads(x) for x in r.text.splitlines()]

def test_automatic_fact_survives_new_chat_then_correction_and_forget(client,monkeypatch):
    import memory_semantic
    # Cross-chat recall requires an embedding model, even with a stored note.
    monkeypatch.setenv('CREW_MEMORY_EMBED_MODEL','fixture-embedding')
    async def embed(_endpoint,_model,texts):
        return [[1,0] for _ in texts]
    monkeypatch.setattr(memory_semantic,'embeddings',embed)
    c,calls,mode=client
    c.patch('/api/projects/personal',json={'settings':{'memory_mode':'auto'}})
    first=events(c,content=mode['quote']);assert first[-1]['type']=='done'
    report=next(x for x in first if x['type']=='memory')['memory'];assert report['saved'][0]['key']=='answer_style'
    remembered=c.get('/api/memory').json()['items'][0]
    recalled=events(c,content='How should you format your answer?')
    report=next(x for x in recalled if x['type']=='memory')['memory']
    assert report['retrieval']['method']=='semantic' and len(report['used'])==1
    answer_call=[x for x in calls if 'format' not in x][-1]
    assert 'I prefer concise bullet points.' in str(answer_call['messages'])
    c.patch('/api/memory/'+str(remembered['id']),json={'version':remembered['version'],'text':'Use concise paragraphs'})
    events(c,content=mode['quote'])
    assert c.get('/api/memory').json()['items'][0]['text']=='Use concise paragraphs'
    c.delete('/api/memory');calls.clear();events(c,content='What do you remember?')
    assert 'Use concise paragraphs' not in str([x for x in calls if 'format' not in x])
    assert c.get('/api/memory').json()['items']==[]

def test_hallucinated_quotes_and_cross_project_recall_are_blocked(client):
    c,calls,mode=client;p=c.post('/api/projects',json={'name':'A'}).json()['id'];q=c.post('/api/projects',json={'name':'B'}).json()['id']
    c.patch('/api/projects/'+p,json={'settings':{'memory_mode':'auto'}})
    mode['quote']='Invented preference';events(c,project_id=p,content='Just a question?')
    assert c.get('/api/memory',params={'project_id':p}).json()['items']==[]
    c.post('/api/memory',params={'project_id':p},json={'key':'private','text':'Private project A fact'})
    calls.clear();events(c,project_id=q,content='What is our private fact?')
    assert 'Private project A fact' not in str(calls)

def test_summary_mode_reuses_cached_source_scoped_summary(client):
    c,calls,mode=client
    with closing(a.db()) as db,db:
        db.execute("INSERT INTO conversations VALUES('long','Long','fixture',0)")
        for i in range(9):
            db.execute("INSERT INTO messages(conversation_id,role,content) VALUES('long','user',?)",('old '+str(i)+' '+('x'*700),))
            db.execute("INSERT INTO messages(conversation_id,role,content) VALUES('long','assistant',?)",('answer '+str(i)+' '+('y'*700),))
    out=events(c,content='Continue',conversation_id='long',context=2048,output_tokens=256,context_mode='summary')
    assert out[-1]['type']=='done',out
    report=next(x for x in out if x['type']=='memory')['memory'];summary=report['summary']
    assert report['summary_metrics']['eval_count']==4 and 'summary_s' in report
    assert summary['through_message_id']<18 and summary['from_message_id']==1
    assert c.get('/api/conversation-memory/long').json()['summary']==summary['summary']
    answer_call=[x for x in calls if 'format' not in x][-1]
    assert 'weekly attendance' in str(answer_call['messages'])
    assert sum(len(x['content'].encode()) for x in answer_call['messages']) <= (2048-256)*3
    other=c.post('/api/projects',json={'name':'Other'}).json()['id']
    assert c.get('/api/conversation-memory/long',params={'project_id':other}).status_code==404
    assert c.delete('/api/conversations/long').status_code==204
    with closing(a.db()) as db:assert db.execute('SELECT count(*) FROM conversation_summaries').fetchone()[0]==0


def test_non_object_summary_result_falls_back_without_losing_answer(client,monkeypatch):
    import memory_context
    c,_,_=client
    with closing(a.db()) as db,db:
        db.execute("INSERT INTO conversations VALUES('long','Long','fixture',0)")
        for i in range(10):
            for role in ('user','assistant'):db.execute("INSERT INTO messages(conversation_id,role,content) VALUES('long',?,?)",(role,'x'*500))
    async def invalid(*args):return [],{}
    monkeypatch.setattr(memory_context.model_backend,'complete_json',invalid)
    out=events(c,content='Continue',conversation_id='long',context=2048,output_tokens=256,context_mode='summary')
    assert out[-1]['type']=='done'
    assert 'summary unavailable' in next(x for x in out if x['type']=='memory')['memory']['warnings'][0].lower()


def test_valid_long_prompt_with_many_distinct_words_completes(client):
    c,_,_=client
    c.patch('/api/projects/personal',json={'settings':{'memory_mode':'auto'}})
    prompt=' '.join('w'+str(i) for i in range(1100))
    out=events(c,content=prompt)
    assert out[-1]['type']=='done',out


def test_cached_summary_fits_a_smaller_current_budget_without_changing_stored_cache(client):
    import memory_context
    c,_,_=client
    with closing(a.db()) as db,db:
        db.execute("INSERT INTO conversations VALUES('cached','Cached','fixture',0)")
        for role in ('user','assistant'):db.execute("INSERT INTO messages(conversation_id,role,content) VALUES('cached',?,?)",(role,'x'*1000))
        db.execute("INSERT INTO conversation_summaries VALUES('cached',2,1,?,'fixture',0,'{}')",('old summary '+('s'*1000),))
    out=events(c,content='q'*5000,conversation_id='cached',context=2048,output_tokens=256,context_mode='summary')
    assert out[-1]['type']=='done',out
    memory=next(x for x in out if x['type']=='memory')['memory']
    assert memory['summary']['truncated'] and memory['summary_metrics']=={}
    with closing(a.db()) as db:assert len(db.execute("SELECT summary FROM conversation_summaries WHERE conversation_id='cached'").fetchone()[0])>1000


def test_noop_automatic_capture_still_reports_and_persists_its_usage(client):
    c,_,mode=client;mode['quote']='A fact never stated by this user'
    c.patch('/api/projects/personal',json={'settings':{'memory_mode':'auto'}})
    out=events(c,content='What is a forecast?')
    memory=next(x for x in out if x['type']=='memory')['memory']
    assert memory['saved']==[] and memory['capture_metrics']['eval_count']==4
    saved=c.get('/api/conversations/'+out[-1]['conversation_id']).json()['messages'][-1]
    assert saved['evidence']['memory']['capture_metrics']['eval_count']==4
