"""Cross-chat history is a distinct, source-grounded semantic memory surface."""
import asyncio
import json
import sqlite3
from contextlib import closing
from types import SimpleNamespace

import pytest

import memory_context
import memory_episodes
import memory_semantic
import memory_store
import workspace_store

QUESTION = ('Suppose a patient with prediabetes has A1C 6, stable on a GLP-1 '
            'for weight loss. Does that qualify for a diabetes diagnosis?')
QUERY = 'What did I ask about the A1C patient example?'
ANSWER = 'An A1C of 6% alone does not establish a diabetes diagnosis.'
PLAN = {'engine':'v2','enabled':[],'plugins':[],'github_repos':[],'instructions':''}


@pytest.fixture
def gateway(tmp_path, monkeypatch):
    file = tmp_path/'history.db'
    def db():
        c=sqlite3.connect(file);c.row_factory=sqlite3.Row;c.execute('PRAGMA foreign_keys=ON');return c
    with closing(db()) as c,c:
        c.executescript('''
            CREATE TABLE conversations(id TEXT PRIMARY KEY);
            CREATE TABLE messages(id INTEGER PRIMARY KEY,conversation_id TEXT REFERENCES conversations(id) ON DELETE CASCADE,role TEXT,content TEXT);
            CREATE TABLE research_evidence(message_id INTEGER PRIMARY KEY REFERENCES messages(id) ON DELETE CASCADE,evidence TEXT);
            CREATE TABLE research_files(id TEXT PRIMARY KEY);
        ''')
        workspace_store.schema(c)
        c.execute("UPDATE projects SET settings=? WHERE id='personal'",(json.dumps({'plugins':[],'memory_mode':'auto'}),))
        # Existing completed transcript predates episodic migration.
        turn(c,'legacy',QUESTION,ANSWER)
        memory_store.schema(c)
    monkeypatch.setenv('CREW_MEMORY_EMBED_MODEL','fixture-embed')
    calls=[]
    async def embed(_endpoint,_model,texts):
        calls.append(texts)
        return [[1,0] if 'A1C' in text else [0,1] for text in texts]
    monkeypatch.setattr(memory_semantic,'embeddings',embed)
    monkeypatch.setattr(memory_store,'recall',lambda *a:pytest.fail('Keyword retrieval must not run'))
    return {'db':db,'OLLAMA':'http://private'}, calls


def turn(c,cid,user,answer,project='personal',evidence=None):
    c.execute('INSERT OR IGNORE INTO conversations VALUES (?)',(cid,))
    workspace_store.attach(c,'conversation',cid,project)
    u=c.execute("INSERT INTO messages(conversation_id,role,content) VALUES (?,'user',?)",(cid,user)).lastrowid
    a=c.execute("INSERT INTO messages(conversation_id,role,content) VALUES (?,'assistant',?)",(cid,answer)).lastrowid
    if evidence is not None:c.execute('INSERT INTO research_evidence VALUES (?,?)',(a,json.dumps(evidence)))
    return u,a


def assemble(gateway,query=QUERY,*,cid=None,pid='personal',previous=(),plan=None):
    req=SimpleNamespace(project_id=pid,conversation_id=cid,model='fixture',context=4096,
                        output_tokens=512,context_mode='recent',content=query,
                        file_ids=[],web_search=False,python=False)
    return asyncio.run(memory_context.assemble(gateway,req,plan or PLAN,list(previous)))


def test_existing_transcript_is_recalled_without_durable_fact_and_cached(gateway):
    b,calls=gateway
    _,note,meta,_=assemble(b)
    assert QUESTION in note and ANSWER in note
    assert 'not' in note and 'historical' in note.lower()
    assert meta['used']==[] and meta['episodes'][0]['user_text']==QUESTION
    assert meta['episodes'][0]['answer']==ANSWER
    assert meta['episodes'][0]['conversation_id']=='legacy'
    assert meta['episodic_retrieval']['method']=='semantic'
    assert meta['episodic_retrieval']['indexed']==1
    with closing(b['db']()) as c:
        assert memory_store.listing(c,'personal')['items']==[]
    assert QUESTION in calls[0] and ANSWER not in str(calls[0])
    _,note,meta,_=assemble(b)
    assert QUESTION in note and calls[-1]==[QUERY]


def test_newly_saved_turns_are_searchable_and_other_project_is_never_embedded(gateway):
    b,calls=gateway
    with closing(b['db']()) as c,c:
        other=workspace_store.create(c,'Other')['id']
        turn(c,'another','A1C OTHER PROJECT SECRET','not shared',other)
        turn(c,'new', 'A1C second patient example', 'Second historical draft.')
    _,note,meta,_=assemble(b)
    assert 'A1C second patient' in note
    assert 'OTHER PROJECT SECRET' not in note and all('OTHER PROJECT SECRET' not in str(call) for call in calls)
    assert {r['conversation_id'] for r in meta['episodes']}=={'legacy','new'}


@pytest.mark.parametrize('mode',['off','explicit'])
def test_off_and_explicit_only_disable_episodes(gateway,mode):
    b,calls=gateway
    with closing(b['db']()) as c,c:
        c.execute("UPDATE projects SET settings=? WHERE id='personal'",(json.dumps({'plugins':[],'memory_mode':mode}),))
        turn(c,'private','A1C while memory is disabled','private answer')
    _,note,meta,_=assemble(b)
    assert QUESTION not in note and not meta['episodes'] and not calls
    assert meta['episodic_retrieval']['method']=='disabled'
    with closing(b['db']()) as c,c:
        c.execute("UPDATE projects SET settings=? WHERE id='personal'",(json.dumps({'plugins':[],'memory_mode':'auto'}),))
    _,note,meta,_=assemble(b)
    assert QUESTION in note and 'while memory is disabled' not in note


def test_same_chat_is_not_recalled_as_episode(gateway):
    b,calls=gateway
    previous=[{'role':'user','content':QUESTION},{'role':'assistant','content':ANSWER}]
    plan={**PLAN,'history_through':2}
    retained,note,meta,_=assemble(b,cid='legacy',previous=previous,plan=plan)
    assert retained==previous and QUESTION not in note and not meta['episodes']


def test_forget_and_source_deletion_stop_recall_without_erasing_transcripts(gateway):
    b,calls=gateway
    with closing(b['db']()) as c,c:
        u,a=turn(c,'fact','My project name is A1C Example.','Okay')
        saved=memory_store.save(c,'personal','name','My project name is A1C Example.',origin='automatic',conversation_id='fact',message_id=u)
    _,note,meta,_=assemble(b)
    assert 'A1C Example' in note
    with closing(b['db']()) as c,c:
        memory_store.remove(c,'personal',saved['id'],saved['version'])
        c.execute("DELETE FROM conversations WHERE id='legacy'")
        assert c.execute('SELECT 1 FROM messages WHERE id=?',(u,)).fetchone()
    _,note,meta,_=assemble(b)
    assert 'A1C Example' not in note and QUESTION not in note and not meta['episodes']
    with closing(b['db']()) as c:
        assert not c.execute('SELECT 1 FROM conversation_episode_vectors').fetchone()


def test_clear_does_not_reindex_past_turns_but_allows_later_ones(gateway):
    b,calls=gateway
    assemble(b)
    with closing(b['db']()) as c,c:
        memory_store.clear(c,'personal')
        turn(c,'later','A1C future question','Later historical response')
    _,note,meta,_=assemble(b)
    assert QUESTION not in note and 'A1C future question' in note
    assert len(meta['episodes'])==1


def test_connector_and_prior_recall_answers_never_cross_conversations(gateway):
    b,calls=gateway
    with closing(b['db']()) as c,c:
        turn(c,'toolchat','A1C repository example','PRIVATE CONNECTOR RESULT',evidence={'sources':[{'kind':'github','text':'PRIVATE CONNECTOR RESULT'}]})
        turn(c,'toolchat','A1C related followup','PRIVATE CONNECTOR RESULT repeated')
        turn(c,'recallchat','A1C retrieval example','FORGOTTEN FACT',evidence={'memory':{'used':[{'id':1}]}})
    # Inspect every relevant candidate independently to avoid tie/limit assumptions.
    _,note,meta,_=assemble(b)
    assert 'PRIVATE CONNECTOR RESULT' not in note and 'FORGOTTEN FACT' not in note
    assert any(e['conversation_id'] in {'toolchat','recallchat'} for e in meta['episodes'])
    assert not any(e.get('answer') for e in meta['episodes'] if e['conversation_id']!='legacy')


def test_deletion_during_embeddings_revalidates_source(gateway,monkeypatch):
    b,calls=gateway
    async def embed(_endpoint,_model,texts):
        with closing(b['db']()) as c,c:c.execute("DELETE FROM conversations WHERE id='legacy'")
        return [[1,0] for _ in texts]
    monkeypatch.setattr(memory_semantic,'embeddings',embed)
    _,note,meta,_=assemble(b)
    assert QUESTION not in note and not meta['episodes']
    with closing(b['db']()) as c:
        assert not c.execute('SELECT 1 FROM conversation_episode_vectors').fetchone()


def test_credential_and_do_not_remember_turns_not_indexed(gateway):
    b,calls=gateway
    with closing(b['db']()) as c,c:
        turn(c,'secret','A1C api_key=secret-value-123456','sensitive')
        turn(c,'private',"Don't remember this A1C private example",'sensitive')
    _,note,meta,_=assemble(b)
    assert 'secret-value' not in note and 'private example' not in note
    assert not any('secret-value' in str(call) or 'private example' in str(call) for call in calls)


def test_hypothetical_patient_question_cannot_be_captured_as_durable_fact(gateway):
    b,_=gateway
    source='Imagine a patient was diagnosed with prediabetes. A1C is 6 and stable on a GLP-1 medication for weight loss. Do they qualify for a diabetes diagnosis? I prefer concise answers.'
    with closing(b['db']()) as c,c:
        uid,_=turn(c,'example',source,'Historical medical example.')
        captured=memory_store.capture(c,'personal','example',uid,[
            {'key':'a1c','quote':'A1C is 6 and stable on a GLP-1 medication for weight loss.'},
            {'key':'prediabetes','quote':'diagnosed with prediabetes'},
            {'key':'style','quote':'I prefer concise answers.','kind':'preference'},
        ],source,memory_store.epoch(c,'personal'))
        assert [row['key'] for row in captured]==['style']


def test_idle_backfill_indexes_older_history_without_new_chat(gateway):
    import memory_episodes
    b,calls=gateway
    with closing(b['db']()) as c,c:
        for i in range(35):
            turn(c,f'noise{i}',f'Unrelated example {i}','Noise')
    for _ in range(10):
        if not asyncio.run(memory_episodes.backfill_one(b)):break
    assert all(len(call)<=memory_episodes.IDLE_BATCH for call in calls)
    _,note,meta,_=assemble(b)
    assert QUESTION in note
    assert meta['episodic_retrieval']['backfill_complete']
    assert calls[-1]==[QUERY]


def test_source_conversation_deletion_does_not_revive_derived_dependency(gateway):
    b,calls=gateway
    with closing(b['db']()) as c,c:
        uid,_=turn(c,'base','A1C budget is $100.','Okay')
        memory_store.capture(c,'personal','base',uid,[{'key':'a1c_budget','quote':'A1C budget is $100.'}],'A1C budget is $100.',0)
        change='Increase the A1C budget by 20%.'
        uid2,_=turn(c,'derived',change,'Okay')
        assert memory_store.capture(c,'personal','derived',uid2,[{'key':'a1c_budget','quote':change,'correction':True}],change,memory_store.epoch(c,'personal'))
        c.execute("DELETE FROM conversations WHERE id='derived'")
    _,note,meta,_=assemble(b)
    assert '$100' not in note


def test_partial_backfill_reports_actual_coverage_without_keyword_search(gateway):
    import memory_episodes
    b,calls=gateway
    with closing(b['db']()) as c,c:
        for i in range(memory_episodes.BACKFILL_BATCH):
            turn(c,f'noise{i}',f'Unrelated example {i}','Noise')
    _,note,meta,_=assemble(b)
    assert QUESTION not in note and meta['episodic_retrieval']['indexed']==memory_episodes.BACKFILL_BATCH
    assert not meta['episodic_retrieval']['backfill_complete']
    _,note,meta,_=assemble(b)
    assert QUESTION in note and meta['episodic_retrieval']['backfill_complete']


def test_pre_migration_known_explicit_or_off_chat_is_not_indexed(gateway):
    b,calls=gateway
    with closing(b['db']()) as c,c:
        turn(c,'olderoff','A1C private old turn','private answer',evidence={'memory':{'mode':'off'}})
    _,note,meta,_=assemble(b)
    assert 'private old turn' not in note and not any('private old turn' in str(call) for call in calls)


def test_long_episode_excerpt_stays_inside_shared_memory_budget(gateway,monkeypatch):
    b,calls=gateway
    monkeypatch.setenv('CREW_MEMORY_CONTEXT_BYTES','1000')
    with closing(b['db']()) as c,c:
        turn(c,'large','A1C long example '+('"é"'*1000),'answer'*300)
    _,note,meta,_=assemble(b)
    assert len(note.encode())<=1000
    assert meta['episodes'][0]['conversation_id']=='large'
    assert meta['episodes'][0]['user_truncated']
    assert 'A1C long example' in note


def test_idle_batch_is_cancelled_when_interactive_work_arrives(gateway,monkeypatch):
    import memory_queue
    b,calls=gateway
    async def scenario():
        started=asyncio.Event();cancelled=[]
        async def slow(*args):
            started.set()
            try:await asyncio.Event().wait()
            finally:cancelled.append(True)
        monkeypatch.setattr(memory_semantic,'embeddings',slow)
        monkeypatch.setattr(memory_queue,'priority',lambda _:False)
        b['lock']=asyncio.Lock()
        batch=asyncio.create_task(memory_queue.idle_episode_batch(b))
        await asyncio.wait_for(started.wait(),1)
        async with b['lock']:
            assert not await asyncio.wait_for(batch,1)
        assert cancelled==[True]
        with closing(b['db']()) as c:
            assert not c.execute('SELECT 1 FROM conversation_episode_vectors').fetchone()
    asyncio.run(scenario())

def test_prior_unclassified_private_turn_prevents_assistant_excerpt(gateway):
    b,_=gateway
    with closing(b['db']()) as c,c:
        # Simulate a long existing source history where the private first turn
        # is outside the foreground and idle indexing batches.
        prior,_=turn(c,'old-private','Do not remember this A1C example: private code redbird','Private response')
        for i in range(20):
            turn(c,'old-private',f'Other historical question {i}','Other answer')
        u,a=turn(c,'old-private','A1C relevant historical question','A1C previous response repeats redbird')
        assert not c.execute('SELECT 1 FROM conversation_episode_exclusions WHERE message_id=?',(prior,)).fetchone()
        req=SimpleNamespace(project_id='personal',conversation_id=None)
        record=memory_episodes.record(c,req,u,a)
        assert record and not record.get('answer')

@pytest.mark.parametrize('action', ['delete_conversation','delete_message','edit_message'])
def test_recalled_source_mutation_invalidates_parked_run_revision(gateway,action):
    b,_=gateway
    _,_,meta,_=assemble(b)
    assert meta['episodes']
    snapshot_revision=meta['revision']
    with closing(b['db']()) as c,c:
        other=workspace_store.create(c,'Other')['id']
        other_revision=memory_store.epoch(c,other)
        m=meta['episodes'][0]
        if action=='delete_conversation':
            c.execute('DELETE FROM conversations WHERE id=?',(m['conversation_id'],))
        elif action=='delete_message':
            c.execute('DELETE FROM messages WHERE id=?',(m['user_message_id'],))
        else:
            c.execute("UPDATE messages SET content='Changed question' WHERE id=?",(m['user_message_id'],))
        # This is the exact epoch condition checked before restoring a paused
        # Engine V2 graph's persisted model messages in runtime.run.
        assert memory_store.epoch(c,'personal')!=snapshot_revision
        assert memory_store.epoch(c,other)==other_revision


def test_repeated_recall_question_preserves_original_grounded_episode(gateway,monkeypatch):
    import math
    b,_=gateway
    async def embed(_endpoint,_model,texts):
        return [[1,0] if text==QUERY else
                [.3968,math.sqrt(1-.3968**2)] if text==QUESTION else [0,1] for text in texts]
    monkeypatch.setattr(memory_semantic,'embeddings',embed)
    # A first recall has only the original source, whose actual semantic score
    # is modest; repeated identical meta-questions score 1.0 and must not hide it.
    _,note,meta,_=assemble(b)
    assert QUESTION in note and ANSWER in note
    for cid in ('recall1','recall2','recall3'):
        with closing(b['db']()) as c,c:
            turn(c,cid,QUERY,'MODEL ECHO: '+QUESTION,evidence={'memory':{'mode':'auto','episodes':meta['episodes']}})
        _,note,meta,_=assemble(b)
        assert QUESTION in note and ANSWER in note
        assert 'MODEL ECHO' not in note
        assert meta['episodes'][0]['conversation_id']=='legacy'
        assert len(meta['episodes'])<=3
    # Past answers/evidence still contain the original excerpt. Its deletion
    # must prevent following the saved provenance, not resurrect the text.
    with closing(b['db']()) as c,c:
        c.execute("DELETE FROM conversations WHERE id='legacy'")
    _,note,meta,_=assemble(b)
    assert QUESTION not in note and ANSWER not in note and 'MODEL ECHO' not in note


def test_prior_episode_pointer_cannot_cross_project_or_bypass_exclusion(gateway,monkeypatch):
    import math
    b,_=gateway
    async def embed(_endpoint,_model,texts):
        return [[1,0] if text==QUERY else [.3968,math.sqrt(1-.3968**2)] for text in texts]
    monkeypatch.setattr(memory_semantic,'embeddings',embed)
    _,_,meta,_=assemble(b)
    with closing(b['db']()) as c,c:
        other=workspace_store.create(c,'Other')['id']
        c.execute("UPDATE projects SET settings=? WHERE id=?",(json.dumps({'plugins':[],'memory_mode':'auto'}),other))
        uid,aid=turn(c,'other-source','A1C source inaccessible','OTHER ANSWER',other)
        turn(c,'recall1',QUERY,'MODEL ECHO',evidence={'memory':{'mode':'auto','episodes':[
            {'conversation_id':'other-source','user_message_id':uid,'assistant_message_id':aid,'user_text':'A1C source inaccessible'},
            *meta['episodes']]}})
        c.execute('INSERT INTO conversation_episode_exclusions VALUES (?)',(meta['episodes'][0]['user_message_id'],))
    _,note,meta,_=assemble(b)
    assert QUESTION not in note and 'OTHER ANSWER' not in note
    assert all(e['conversation_id']=='recall1' for e in meta['episodes'])


def test_strong_semantic_current_notes_displace_weak_unrelated_past_exchange(gateway,monkeypatch):
    b,_=gateway
    with closing(b['db']()) as c,c:
        # The note and the unrelated history are in the same workspace.
        u,_=turn(c,'atlas','Project Atlas budget is ten thousand dollars.','Noted.')
        memory_store.save(c,'personal','atlas budget','Project Atlas budget is ten thousand dollars.',
                          origin='automatic',conversation_id='atlas',message_id=u)
        turn(c,'generic','Summarize the information I just provided.','A generic summary.')
    async def embedding(_endpoint,_model,texts):
        # Real ranking and cache; deterministic vectors isolate relative
        # evidence strength from unrelated words and provider behavior.
        return [[1.,0.] if 'Atlas' in text else [.52,.85416626016] if 'Summarize' in text else [0.,1.] for text in texts]
    monkeypatch.setattr(memory_semantic,'embeddings',embedding)
    _,_,meta,_=assemble(b,'What were the latest details about Project Atlas?')
    assert len(meta['used'])==1 and meta['used'][0]['source_conversation_id']=='atlas'
    assert not meta['episodes'],meta['episodes']
