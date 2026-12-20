import sqlite3
import pytest
from fastapi import HTTPException
import memory_store as m

@pytest.fixture
def db():
    c=sqlite3.connect(':memory:');c.row_factory=sqlite3.Row;c.execute('PRAGMA foreign_keys=ON')
    c.executescript("CREATE TABLE projects(id TEXT PRIMARY KEY); INSERT INTO projects VALUES ('personal'),('a'),('b'); CREATE TABLE conversations(id TEXT PRIMARY KEY); INSERT INTO conversations VALUES ('chat-a'); CREATE TABLE messages(id INTEGER PRIMARY KEY,conversation_id TEXT REFERENCES conversations(id) ON DELETE CASCADE); INSERT INTO messages VALUES(1,'chat-a');")
    m.schema(c);yield c;c.close()

def test_memory_scope_optimistic_correction_and_forget(db):
    item=m.save(db,'a','format','Use concise bullet points')
    assert m.listing(db,'b')['items']==[]
    with pytest.raises(HTTPException) as err:m.edit(db,'b',item['id'],item['version'],'wrong')
    assert err.value.status_code==404
    changed=m.edit(db,'a',item['id'],item['version'],'Use short paragraphs')
    assert changed['version']==item['version']+1 and m.epoch(db,'a')==2
    with pytest.raises(HTTPException) as err:m.edit(db,'a',item['id'],item['version'],'stale')
    assert err.value.status_code==409
    m.remove(db,'a',item['id'],changed['version'])
    assert m.listing(db,'a')['items']==[] and m.epoch(db,'a')==3

def test_auto_memory_requires_quote_and_current_epoch_and_cascades(db):
    source='For this project I prefer concise bullet points.'
    candidates=[{'key':'style','quote':'I prefer concise bullet points.'}]
    assert m.capture(db,'a','chat-a',1,candidates,source,0)[0]['text']==candidates[0]['quote']
    assert m.capture(db,'a','chat-a',1,[{'key':'fake','quote':'Fabricated fact'}],source,m.epoch(db,'a'))==[]
    before=m.epoch(db,'a');m.clear(db,'a')
    assert m.capture(db,'a','chat-a',1,candidates,source,before)==[]
    m.capture(db,'a','chat-a',1,candidates,source,m.epoch(db,'a'))
    m.save(db,'a','manual','Keep this independent note')
    db.execute("DELETE FROM conversations WHERE id='chat-a'")
    assert [x['key'] for x in m.listing(db,'a')['items']]==['manual']

def test_recall_is_budgeted_relevant_and_project_scoped(db):
    m.save(db,'a','forecast','Forecast weekly attendance with prediction intervals')
    m.save(db,'a','style','Use short paragraphs')
    m.save(db,'b','private','Another project secret')
    items=m.recall(db,'a','attendance forecast',160)
    assert items[0]['key']=='forecast'
    assert all(x['project_id']=='a' for x in items)
    assert len(m.context(items).encode())<=160
    assert m.recall(db,'a','anything',0)==[]

def test_clear_and_project_delete_remove_every_memory(db):
    m.save(db,'a','x','One');m.save(db,'a','y','Two');m.clear(db,'a')
    assert m.listing(db,'a')['items']==[]
    m.save(db,'a','x','Again');db.execute("DELETE FROM projects WHERE id='a'")
    assert db.execute("SELECT count(*) FROM project_memories").fetchone()[0]==0

def test_automatic_updates_do_not_overwrite_manual_corrections(db):
    m.save(db,'a','style','Explicitly corrected by user')
    source='I prefer bullets.'
    assert m.capture(db,'a','chat-a',1,[{'key':'style','quote':source}],source,m.epoch(db,'a'))==[]
    assert m.listing(db,'a')['items'][0]['text']=='Explicitly corrected by user'

def test_listing_paginates_without_a_total_memory_cap(db):
    for i in range(105):m.save(db,'a',str(i),'Fact '+str(i))
    first=m.listing(db,'a',limit=40);second=m.listing(db,'a',after=first['next'],limit=40)
    third=m.listing(db,'a',after=second['next'],limit=40)
    assert len(first['items'])+len(second['items'])+len(third['items'])==105
    assert third['next'] is None


def test_valid_long_prompt_never_expands_sql_expression_depth(db):
    m.save(db,'a','forecast','Forecast weekly attendance')
    query=' '.join('word'+str(i) for i in range(1500))
    assert len(query)<20000
    assert m.recall(db,'a',query,4096)==[]


def test_unrelated_facts_are_excluded_but_preferences_apply_across_responses(db):
    m.save(db,'a','forecast','Forecast weekly attendance')
    preference=m.save(db,'a','style','Use concise bullet points',kind='preference')
    items=m.recall(db,'a','Calculate 2+2',4096)
    assert [x['id'] for x in items]==[preference['id']]
    assert len(m.recall(db,'a','What do you remember?',4096))==2


def test_lexical_word_boundaries_and_bounded_recall(db):
    m.save(db,'a','release','production is healthy')
    target=m.save(db,'a','pull_request','PR review requires approval')
    assert [x['id'] for x in m.recall(db,'a','PR',4096)]==[target['id']]
    for i in range(25):m.save(db,'a',f'pr_note_{i}',f'PR note {i}')
    assert len(m.recall(db,'a','PR',4096))<=m.MAX_RECALLED
