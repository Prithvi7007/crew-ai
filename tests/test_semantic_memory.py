"""Local semantic memory retrieval must be bounded, project scoped and optional."""
import asyncio
import sqlite3
from types import SimpleNamespace

import pytest
import memory_semantic as semantic
import memory_store


def test_hybrid_finds_paraphrase_and_preserves_preference():
    rows=[
        {'id':1,'key':'budget','text':'The cap is 500 dollars.','kind':'fact','updated':1},
        {'id':2,'key':'transport','text':'Use the train.','kind':'preference','updated':2},
        {'id':3,'key':'color','text':'Blue.','kind':'fact','updated':3},
    ]
    selected=semantic.choose([1,0],rows,[[1,0],[0,1],[0,1]],[],4096)
    assert [x['id'] for x in selected]==[1,2]
    assert semantic.choose([1,0],rows,[[1,0],[0,1],[0,1]],[],2)==[]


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


def test_disabled_model_returns_lexical_without_network(monkeypatch):
    monkeypatch.delenv('CREW_MEMORY_EMBED_MODEL',raising=False)
    lexical=[{'id':1}]
    result,meta=asyncio.run(semantic.recall({},SimpleNamespace(),100,lexical,0,'auto'))
    assert result==lexical
    assert meta['method']=='lexical'


def test_local_model_unavailable_falls_back(monkeypatch):
    monkeypatch.setenv('CREW_MEMORY_EMBED_MODEL','fixture-embed')
    class Conn:
        def close(self):pass
        def __enter__(self):return self
        def __exit__(self,*args):pass
    monkeypatch.setattr(semantic,'corpus',lambda *a:([{'id':1,'key':'budget','text':'note'}],{}))
    async def fail(*args):raise ValueError('bad embedding response')
    monkeypatch.setattr(semantic,'embeddings',fail)
    lexical=[{'id':1}]
    result,meta=asyncio.run(semantic.recall({'db':Conn,'OLLAMA':'http://localhost:11434'},SimpleNamespace(project_id='personal',content='query'),100,lexical,0,'auto'))
    assert result==lexical
    assert meta['method']=='lexical'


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
    result,meta=asyncio.run(semantic.recall({'db':Conn,'OLLAMA':'http://localhost:11434'},SimpleNamespace(project_id='personal',content='query'),100,[{'id':1}],1,'auto'))
    assert result==[]
    assert meta['method']=='lexical'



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
    result,meta=asyncio.run(semantic.recall(gateway,req,4096,[],revision,'auto'))
    assert result[0]['id']==note['id'] and meta['indexed']==31
    result,meta=asyncio.run(semantic.recall(gateway,req,4096,[],revision,'auto'))
    assert len(calls[-1])==1 and result[0]['id']==note['id']
    with db() as c:
        memory_store.edit(c,'personal',note['id'],note['version'],'The cap is 600 dollars.')
        assert not c.execute('SELECT 1 FROM project_memory_vectors WHERE memory_id=?',(note['id'],)).fetchone()
        revision=memory_store.epoch(c,'personal')
    asyncio.run(semantic.recall(gateway,req,4096,[],revision,'auto'))
    assert len(calls[-1])==2


def test_recall_caps_and_deduplicates_relevant_history():
    old={'id':1,'key':'deployment_version','text':'Current release is v0.15.0','kind':'fact','origin':'automatic','updated':1}
    new={'id':2,'key':'deployment_current_version','text':'Current release is v0.16.0','kind':'fact','origin':'automatic','updated':2}
    rows=[old,new]+[{'id':i,'key':f'project_note_{i}','text':f'Project fact {i}','kind':'fact','origin':'automatic','updated':i} for i in range(3,33)]
    # The two release facts are semantic near duplicates on overlapping keys.
    vectors=[[1,0],[1,0]]+[[.8,.6]]*30
    selected=semantic.choose([1,0],rows,vectors,rows,4096,'What is the deployment version and project status?')
    assert len(selected)<=memory_store.MAX_RECALLED
    assert new in selected and old not in selected


def test_unrelated_keyword_hits_do_not_expand_semantic_recall():
    rows=[{'id':1,'key':'spending_limit','text':'The cap is 500 dollars.','kind':'fact','updated':1}]
    rows.extend({'id':i,'key':f'operation_{i}','text':f'Project usage note {i}','kind':'fact','updated':i} for i in range(2,40))
    selected=semantic.choose([1,0],rows,[[1,0]]+[[0,1]]*38,rows,4096,'Project spending limit')
    assert selected[0]['id']==1
    assert len(selected)<=3


def test_manual_correction_wins_over_near_duplicate():
    rows=[
        {'id':1,'key':'preferred_model','text':'Use model A','kind':'preference','origin':'manual','updated':1},
        {'id':2,'key':'preferred_model_name','text':'Use model B','kind':'preference','origin':'automatic','updated':2},
    ]
    assert semantic.choose([1,0],rows,[[1,0],[1,0]],[],4096,'preferred model')==[rows[0]]
