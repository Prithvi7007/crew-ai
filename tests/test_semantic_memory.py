"""Local semantic memory retrieval must be bounded, project scoped and optional."""
import asyncio
import sqlite3
from types import SimpleNamespace

import pytest
import memory_semantic as semantic
import memory_store


def test_semantic_finds_paraphrase_and_preserves_preference():
    rows=[
        {'id':1,'key':'budget','text':'The cap is 500 dollars.','kind':'fact','updated':1},
        {'id':2,'key':'transport','text':'Use the train.','kind':'preference','updated':2},
        {'id':3,'key':'color','text':'Blue.','kind':'fact','updated':3},
    ]
    selected=semantic.choose([1,0],rows,[[1,0],[0,1],[0,1]],4096)
    assert [x['id'] for x in selected]==[1,2]
    assert semantic.choose([1,0],rows,[[1,0],[0,1],[0,1]],2)==[]


@pytest.mark.parametrize('value',[[],[0,0],[float('nan')],[float('inf')],[True],[1e30],['1']])
def test_bad_embeddings_rejected(value):
    with pytest.raises(ValueError):semantic.unit(value)


def test_candidates_never_cross_projects():
    c=sqlite3.connect(':memory:')
    c.row_factory=sqlite3.Row
    c.execute('CREATE TABLE projects(id TEXT PRIMARY KEY)')
    c.executemany('INSERT INTO projects VALUES (?)',[('personal',),('other',)])
    c.execute('CREATE TABLE project_memories(id INTEGER,project_id TEXT,updated REAL)')
    c.executemany('INSERT INTO project_memories VALUES (?,?,?)',[(i,'personal' if i<30 else 'other',i) for i in range(60)])
    result=semantic.candidates(c,'personal',[])
    assert len(result)==semantic.MAX_CANDIDATES
    assert all(r['project_id']=='personal' for r in result)
    c.close()


def test_unconfigured_model_returns_unavailable_without_network(monkeypatch):
    monkeypatch.delenv('CREW_MEMORY_EMBED_MODEL',raising=False)
    result,meta=asyncio.run(semantic.recall({},SimpleNamespace(),100,0,'auto'))
    assert result==[]
    assert meta['method']=='unavailable'
    assert 'model not enabled' in meta['reason']


def test_local_model_unavailable_does_not_fall_back(monkeypatch):
    monkeypatch.setenv('CREW_MEMORY_EMBED_MODEL','fixture-embed')
    class Conn:
        def close(self):pass
        def __enter__(self):return self
        def __exit__(self,*args):pass
    monkeypatch.setattr(semantic,'corpus',lambda *a:([{'id':1,'key':'budget','text':'note'}],{}))
    async def fail(*args):raise ValueError('bad embedding response')
    monkeypatch.setattr(semantic,'embeddings',fail)
    result,meta=asyncio.run(semantic.recall({'db':Conn,'OLLAMA':'http://localhost:11434'},SimpleNamespace(project_id='personal',content='budget note'),100,0,'auto'))
    assert result==[]
    assert meta['method']=='unavailable'


def test_revision_change_discards_semantic_snapshot(monkeypatch):
    monkeypatch.setenv('CREW_MEMORY_EMBED_MODEL','fixture-embed')
    class Conn:
        def close(self):pass
        def __enter__(self):return self
        def __exit__(self,*args):pass
    monkeypatch.setattr(semantic,'corpus',lambda *a:([{'id':1,'key':'budget','text':'note'}],{}))
    monkeypatch.setattr(memory_store,'epoch',lambda *a:2)
    async def vectors(*args):return [[1,0],[1,0]]
    monkeypatch.setattr(semantic,'embeddings',vectors)
    result,meta=asyncio.run(semantic.recall({'db':Conn,'OLLAMA':'http://localhost:11434'},SimpleNamespace(project_id='personal',content='query'),100,1,'auto'))
    assert result==[]
    assert meta['method']=='unavailable'



def test_persistent_embeddings_search_old_notes_and_invalidate(tmp_path,monkeypatch):
    file=tmp_path/'memory.db'
    def db():
        c=sqlite3.connect(file);c.row_factory=sqlite3.Row;c.execute('PRAGMA foreign_keys=ON');return c
    with db() as c:
        c.execute('CREATE TABLE projects(id TEXT PRIMARY KEY)')
        c.execute('CREATE TABLE conversations(id TEXT PRIMARY KEY)')
        c.execute('CREATE TABLE messages(id INTEGER PRIMARY KEY)')
        c.executemany('INSERT INTO projects VALUES (?)',[('personal',),('other',)])
        memory_store.schema(c)
        note=memory_store.save(c,'personal','old','The cap is 500 dollars.')
        for i in range(30):memory_store.save(c,'personal',f'irrelevant{i}','Unrelated color preference')
        memory_store.save(c,'other','private','Other workspace secret')
        revision=memory_store.epoch(c,'personal')
    monkeypatch.setenv('CREW_MEMORY_EMBED_MODEL','fixture-embed')
    monkeypatch.delenv('CREW_MEMORY_EMBED_URL',raising=False)
    calls=[]
    async def embed(endpoint,model,texts):
        calls.append(texts)
        assert not any('Other workspace' in t for t in texts)
        return [[1,0] if 'limit' in t or '500' in t else [0,1] for t in texts]
    monkeypatch.setattr(semantic,'embeddings',embed)
    req=SimpleNamespace(project_id='personal',content='What is my spending limit?')
    gateway={'db':db,'OLLAMA':'http://localhost:11434'}
    result,meta=asyncio.run(semantic.recall(gateway,req,4096,revision,'auto'))
    assert result[0]['id']==note['id'] and meta['indexed']==31 and meta['method']=='semantic'
    result,meta=asyncio.run(semantic.recall(gateway,req,4096,revision,'auto'))
    assert len(calls[-1])==1 and result[0]['id']==note['id']
    with db() as c:
        memory_store.edit(c,'personal',note['id'],note['version'],'The cap is 600 dollars.')
        assert not c.execute('SELECT 1 FROM project_memory_vectors WHERE memory_id=?',(note['id'],)).fetchone()
        revision=memory_store.epoch(c,'personal')
    asyncio.run(semantic.recall(gateway,req,4096,revision,'auto'))
    assert len(calls[-1])==2


def test_recall_caps_and_deduplicates_relevant_history():
    old={'id':1,'key':'deployment_version','text':'Current release is v0.15.0','kind':'fact','origin':'automatic','updated':1}
    new={'id':2,'key':'deployment_current_version','text':'Current release is v0.16.0','kind':'fact','origin':'automatic','updated':2}
    rows=[old,new]+[{'id':i,'key':f'project_note_{i}','text':f'Project fact {i}','kind':'fact','origin':'automatic','updated':i} for i in range(3,33)]
    # The two release facts are semantic near duplicates on overlapping keys.
    vectors=[[1,0],[1,0]]+[[.8,.6]]*30
    selected=semantic.choose([1,0],rows,vectors,4096)
    assert len(selected)<=memory_store.MAX_RECALLED
    assert new in selected and old not in selected


def test_unrelated_keyword_hits_do_not_expand_semantic_recall():
    rows=[{'id':1,'key':'spending_limit','text':'The cap is 500 dollars.','kind':'fact','updated':1}]
    rows.extend({'id':i,'key':f'operation_{i}','text':f'Project usage note {i}','kind':'fact','updated':i} for i in range(2,40))
    selected=semantic.choose([1,0],rows,[[1,0]]+[[0,1]]*38,4096)
    assert selected[0]['id']==1
    assert len(selected)==1


def test_manual_correction_wins_over_near_duplicate():
    rows=[
        {'id':1,'key':'preferred_model','text':'Use model A','kind':'preference','origin':'manual','updated':1},
        {'id':2,'key':'preferred_model_name','text':'Use model B','kind':'preference','origin':'automatic','updated':2},
    ]
    assert semantic.choose([1,0],rows,[[1,0],[1,0]],4096)==[rows[0]]


def test_relative_margin_recalls_only_clear_paraphrase():
    import math
    rows=[
        {'id':1,'key':'orion_project_manager','text':'Sarah is the project manager for Orion.','kind':'fact','updated':1},
        {'id':2,'key':'orion_project_budget','text':'Orion project budget is $5,400.','kind':'fact','updated':2},
        {'id':3,'key':'orion_project_deadline','text':'Orion project deadline is March 1.','kind':'fact','updated':3},
    ]
    query='Who is responsible for overseeing the initiative?'
    vec=lambda score:[score, math.sqrt(1-score*score)]
    assert not any(memory_store.lexical_scores(rows,query).values())
    # Measured MiniLM scores for a no-keyword-overlap query; note 1 is the
    # only candidate with sufficient absolute signal and relative margin.
    assert semantic.choose([1,0],rows,[vec(s) for s in [.348,.115,.190]],4096)==[rows[0]]
    assert semantic.choose([1,0],rows,[vec(s) for s in [.348,.280,.190]],4096)==[]
    assert semantic.choose([1,0],rows,[vec(s) for s in [.25,-.14,-.12]],4096)==[]
    assert semantic.choose([1,0],rows,[vec(s) for s in [-.08,-.14,-.12]],4096)==[]
    # Low-confidence candidates cannot expand a strong semantic result.
    assert semantic.choose([1,0],rows,[vec(s) for s in [.75,.12,.19]],4096)==[rows[0]]
    assert semantic.note_input(rows[0]).startswith('orion project manager\n')


def test_partial_backfill_does_not_supply_unindexed_exact_match(tmp_path,monkeypatch):
    file=tmp_path/'partial.db'
    def db():
        c=sqlite3.connect(file);c.row_factory=sqlite3.Row;c.execute('PRAGMA foreign_keys=ON');return c
    with db() as c:
        c.executescript('CREATE TABLE projects(id TEXT PRIMARY KEY); CREATE TABLE conversations(id TEXT PRIMARY KEY); CREATE TABLE messages(id INTEGER PRIMARY KEY);')
        c.execute("INSERT INTO projects VALUES ('personal')")
        memory_store.schema(c)
        old=memory_store.save(c,'personal','exact_budget','Exact budget is $1000.')
        for i in range(semantic.BACKFILL_BATCH):
            memory_store.save(c,'personal',f'unrelated_{i}',f'Unrelated note number {i}')
        revision=memory_store.epoch(c,'personal')
    monkeypatch.setenv('CREW_MEMORY_EMBED_MODEL','fixture-embed')
    monkeypatch.setattr(memory_store,'lexical_scores',lambda *a:pytest.fail('Keyword scoring must not run'))
    async def embed(_endpoint,_model,texts):
        return [[1,0] if i==0 or '$1000' in t else [0,1] for i,t in enumerate(texts)]
    monkeypatch.setattr(semantic,'embeddings',embed)
    req=SimpleNamespace(project_id='personal',content='Exact budget')
    gateway={'db':db,'OLLAMA':'http://127.0.0.1:18181'}
    result,meta=asyncio.run(semantic.recall(gateway,req,4096,revision,'auto'))
    assert result==[] and meta['method']=='semantic'
    assert meta['indexed']==semantic.BACKFILL_BATCH and not meta['backfill_complete']
    result,meta=asyncio.run(semantic.recall(gateway,req,4096,revision,'auto'))
    assert [x['id'] for x in result]==[old['id']] and meta['backfill_complete']

def test_source_coherent_recall_expands_current_corrected_facts_from_measured_paraphrase():
    """Actual MiniLM scores from the isolated Atlas Qwen4 diagnostic."""
    import math
    rows=[
        {'id':1,'key':'project_atlas_name','text':"I'm planning a project called Project Atlas",'source_message_id':5},
        {'id':2,'key':'project_atlas_manager','text':'Sarah is the project manager','source_message_id':5},
        {'id':3,'key':'project_atlas_budget','text':'the budget is $10,200','source_message_id':7,'_source_ids':(5,7)},
        {'id':4,'key':'project_atlas_deadline','text':'project atlas deadline: April 1','source_message_id':7,'_source_ids':(5,7)},
        {'id':5,'key':'project_atlas_description','text':"We're building a forecasting application",'source_message_id':5},
        {'id':6,'key':'unrelated_budget','text':'The museum budget is $23,000','source_message_id':9},
        {'id':7,'key':'unrelated_later_fact','text':'The parking space is reserved','source_message_id':7+100},
    ]
    rows=[{**r,'kind':'fact','origin':'automatic','source_conversation_id':'atlas' if r['id']<=5 or r['id']==7 else 'museum','updated':r['id']} for r in rows]
    vec=lambda score:[score,math.sqrt(1-score*score)]
    scores=[.1564,.2187,.2848,.2802,.5263,.27,.24]
    vectors=[[score]+[math.sqrt(1-score*score) if i==j else 0. for j in range(len(scores))] for i,score in enumerate(scores)]
    selected=semantic.choose([1]+[0]*len(scores),rows,vectors,4096)
    assert selected[0]['id']==5
    assert {r['id'] for r in selected}=={1,2,3,4,5}
    # Same-conversation but unrelated later turns cannot expand the group;
    # no weak matches from the other project or a global threshold fallback.
    assert len(semantic.choose([1]+[0]*len(scores),rows,vectors,2))==0


def test_source_expansion_does_not_activate_without_a_semantic_anchor():
    import math
    rows=[{'id':i,'key':f'fact_{i}','text':f'The project has fact {i}.','kind':'fact',
           'origin':'automatic','source_message_id':10,'source_conversation_id':'shared','updated':i}
          for i in range(1,5)]
    vec=lambda s:[s,math.sqrt(1-s*s)]
    assert semantic.choose([1,0],rows,[vec(s) for s in [.29,.28,.27,.26]],4096)==[]


def test_source_dependencies_of_current_notes_are_available_for_grouping(tmp_path):
    file=tmp_path/'cohesion.db'
    with sqlite3.connect(file) as c:
        c.row_factory=sqlite3.Row
        c.executescript("CREATE TABLE projects(id TEXT PRIMARY KEY); CREATE TABLE conversations(id TEXT PRIMARY KEY); CREATE TABLE messages(id INTEGER PRIMARY KEY);")
        c.execute("INSERT INTO projects VALUES ('personal')")
        c.execute("INSERT INTO conversations VALUES ('atlas')")
        c.executemany("INSERT INTO messages VALUES (?)",[(5,),(7,)])
        memory_store.schema(c)
        note=memory_store.save(c,'personal','project_budget','The budget is $10,200',origin='automatic',conversation_id='atlas',message_id=7)
        c.execute("INSERT INTO memory_source_dependencies VALUES (?,?)",(note['id'],5))
        rows,_=semantic.corpus(c,'personal','fixture')
        assert set(rows[0]['_source_ids'])=={5,7}
