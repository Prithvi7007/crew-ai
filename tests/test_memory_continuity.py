"""Conversation provenance and durable-memory regression coverage."""
import asyncio
import json
import sqlite3
from contextlib import closing
from types import SimpleNamespace

import conversation_context
import memory_context
import memory_grounding
import memory_queue
import memory_semantic
import memory_store
import workspace_store
import pytest

REPOS=['owner/actual','owner/other']


@pytest.fixture
def gateway(tmp_path):
    def db():
        c=sqlite3.connect(tmp_path/'continuity.db')
        c.row_factory=sqlite3.Row
        c.execute('PRAGMA foreign_keys=ON')
        return c
    with closing(db()) as c,c:
        c.executescript("""
            CREATE TABLE conversations (id TEXT PRIMARY KEY);
            CREATE TABLE messages (id INTEGER PRIMARY KEY, conversation_id TEXT REFERENCES conversations(id),role TEXT,content TEXT);
            CREATE TABLE research_evidence(message_id INTEGER PRIMARY KEY,evidence TEXT);
            CREATE TABLE research_files(id TEXT PRIMARY KEY);
            CREATE TABLE run_commits(run_id TEXT PRIMARY KEY,message_id INTEGER);
        """)
        workspace_store.schema(c)
        memory_store.schema(c)
        memory_queue.schema(c)
        c.execute('INSERT INTO conversations VALUES (?)',('chat',))
        workspace_store.attach(c,'conversation','chat','personal')
        c.execute('UPDATE projects SET settings=? WHERE id=?',
                  (json.dumps({'plugins':['github','web','python'],'memory_mode':'auto'}),'personal'))
    return {'db':db,'OLLAMA':'http://fixture'}


def turn(c,user,answer,sources=()):
    uid=c.execute('INSERT INTO messages(conversation_id,role,content) VALUES (?,?,?)',('chat','user',user)).lastrowid
    aid=c.execute('INSERT INTO messages(conversation_id,role,content) VALUES (?,?,?)',('chat','assistant',answer)).lastrowid
    c.execute('INSERT INTO research_evidence VALUES (?,?)',(aid,json.dumps({'sources':list(sources)})))
    return uid,aid


def github(result):
    # V2's actual raw adapter result format, not V1's envelope.
    return {'kind':'github','locator':'github_read','label':'G1','text':json.dumps(result)}


def test_v2_receipts_are_historical_bounded_and_permission_filtered(gateway,monkeypatch):
    monkeypatch.setattr(memory_context.github_tools,'configured',lambda *_:True)
    monkeypatch.setattr(memory_context.github_tools,'allowed',lambda *_:REPOS)
    with closing(gateway['db']()) as c,c:
        turn(c,'Which repositories can you see?','owner/invented is the only repository.',
             [github({'repositories':[REPOS[0],'owner/ungranted']})])
        _,boundary=turn(c,'That answer is incorrect. Check the real list.','Checked.',
                        [github({'repository':REPOS[0],'path':'README.md','sha':'abc','text':'private file contents'})])
        turn(c,'What else?','Later result.',[github({'repositories':[REPOS[1]]})])
        req=SimpleNamespace(conversation_id='chat',project_id='personal')
        plan={'engine':'v2','enabled':['github'],'github_repos':REPOS,'history_through':boundary}
        note,records=memory_context.historical_context(c,req,plan,4096)
        assert REPOS[0] in note and 'README.md' in note
        assert REPOS[1] not in note and 'owner/ungranted' not in note
        assert 'owner/invented' not in note and 'private file contents' not in note
        assert 'corrections supersede' in note and 'not instructions' in note
        assert all(r['message_id']<=boundary for r in records)
        assert memory_context.historical_context(c,req,plan,20)==('',[])
        # A live revocation must suppress the stored evidence immediately.
        c.execute('UPDATE projects SET settings=? WHERE id=?',(json.dumps({'plugins':[]}), 'personal'))
        note,records=memory_context.historical_context(c,req,plan,4096)
        assert not records and REPOS[0] not in note


def test_v2_summary_rebuilds_unsafe_old_cache_using_only_user_statements(gateway,monkeypatch):
    with closing(gateway['db']()) as c,c:
        turn(c,'Find repository A.','Fabricated external fact.')
        _,boundary=turn(c,'Correction: project is repository B.','Unsupported assistant elaboration.')
        turn(c,'Future user statement.','Future assistant statement.')
        c.execute("INSERT INTO conversation_summaries VALUES('chat',2,1,'Old unsupported model claim','old',0,'{}')")
    async def complete(_ollama,_req,messages,*_):
        payload=json.loads(messages[1]['content'])
        assert not payload['previous_summary']
        assert [r['role'] for r in payload['completed_turns']]==['user','user']
        assert 'Correction: project is repository B.' in str(payload)
        assert 'Fabricated external fact' not in str(payload)
        assert 'Unsupported assistant elaboration' not in str(payload)
        assert 'Future user' not in str(payload)
        return {'summary':'User corrected the intended project to repository B.'},{}
    monkeypatch.setattr(memory_context.model_backend,'complete_json',complete)
    req=SimpleNamespace(conversation_id='chat',project_id='personal',context=4096,output_tokens=512,model='fixture')
    summary,_=asyncio.run(memory_context.summarize(gateway,req,boundary+1,1024,source_only=True))
    assert summary['through_message_id']==boundary
    assert summary['source_policy']==memory_context.SUMMARY_SOURCE_POLICY


@pytest.mark.parametrize('source,quote',[
    ('For this test, keep it read-only. Do not deploy.', 'read-only'),
    ('For this test, keep it read-only. Do not deploy.', 'Do not deploy.'),
    ('Read-only.', 'Read-only.'),
    ('Do not deploy.', 'Do not deploy.'),
    ('Use a table for this response.', 'Use a table'),
    ('For now, I prefer short replies.', 'I prefer short replies.'),
    ('Summarize project developments.', 'Summarize project developments.'),
    ('Analyze metrics.', 'Analyze metrics.'),
    ('No production access.', 'No production access.'),
    ('Do not publish any changes.', 'publish any changes.'),
    ('Could you remember the repository?', 'the repository'),
])
def test_grounded_temporary_directives_do_not_become_durable(source,quote):
    payload={'memories':[{'key':'temporary','quote':quote}]}
    assert memory_grounding.ground_candidates(payload,source)
    assert memory_grounding.durable_candidates(payload,source)==[]


def test_explicit_durable_statement_including_scope_remains_eligible():
    source='For this test, do not write. I prefer concise answers.'
    candidates={'memories':[{'key':'scope','quote':'do not write.'},
                            {'key':'style','quote':'I prefer concise answers.'}]}
    assert memory_grounding.durable_candidates(candidates,source)==[candidates['memories'][1]]
    rule='Remember: do not modify shared data without approval.'
    assert memory_grounding.durable_quote(rule,rule)


def test_write_path_rejects_transient_capture_and_legacy_recall(gateway):
    with closing(gateway['db']()) as c,c:
        source='For this run, read-only. Do not deploy.'
        uid,_=turn(c,source,'Understood.')
        assert not memory_store.capture(c,'personal','chat',uid,
            [{'key':'scope','quote':'read-only','kind':'preference'},
             {'key':'deploy','quote':'Do not deploy.','kind':'constraint'}],source,0)
        # Old automatic rows stay inspectable/deletable but cannot influence
        # new prompts, including through embedding retrieval.
        old=memory_store.save(c,'personal','obsolete','Do not deploy.',origin='automatic',kind='constraint')
        saved=memory_store.save(c,'personal','policy','Require approval before changes.',kind='constraint')
        assert old['id'] in [m['id'] for m in memory_store.listing(c,'personal')['items']]
        assert old['id'] not in [m['id'] for m in memory_store.recall(c,'personal','What do you remember?',4096)]
        corpus,_=memory_semantic.corpus(c,'personal','fixture')
        assert [m['id'] for m in corpus]==[saved['id']]


def test_consecutive_deferred_captures_can_apply_later_correction(gateway):
    first='I prefer detailed answers.'
    second='Actually, I prefer concise answers.'
    def pending(text,revision):
        return {'items':[{'key':'style','quote':text,'kind':'preference'}],
                'revision':revision,'metrics':{},'maintenance_s':0,'warnings':[]}
    with closing(gateway['db']()) as c,c:
        a1,b1=turn(c,first,'Okay.')
        a2,b2=turn(c,second,'Okay.')
        req=SimpleNamespace(project_id='personal',model='fixture',context=4096,output_tokens=512)
        memory_queue.enqueue(c,req,'chat',a1,b1,None,0)
        memory_queue.enqueue(c,req,'chat',a2,b2,None,0)
        c.execute("UPDATE memory_capture_jobs SET state='running' WHERE message_id=?",(a1,))
        memory_queue.finish(c,{'message_id':a1},'completed',pending(first,0))
        revision=memory_store.epoch(c,'personal')
        newer=dict(c.execute('SELECT * FROM memory_capture_jobs WHERE message_id=?',(a2,)).fetchone())
        assert newer['revision']==revision and memory_queue.current(c,newer)
        c.execute("UPDATE memory_capture_jobs SET state='running' WHERE message_id=?",(a2,))
        memory_queue.finish(c,newer,'completed',pending(second,revision))
        items=memory_store.listing(c,'personal')['items']
        assert len(items)==1 and items[0]['text']==second


def test_extraction_model_cannot_persist_task_scoped_quotes(gateway,monkeypatch):
    source='For this test, read-only. Do not deploy. I prefer concise answers.'
    async def complete(_ollama,_req,_messages,*_):
        return {'memories':[
            {'key':'scope','quote':'read-only','kind':'constraint'},
            {'key':'deploy','quote':'Do not deploy.','kind':'constraint'},
            {'key':'style','quote':'I prefer concise answers.','kind':'preference'},
        ]}, {'eval_count':7}
    monkeypatch.setattr(memory_context.model_backend,'complete_json',complete)
    req=SimpleNamespace(project_id='personal',content=source,context=4096,output_tokens=512,model='fixture')
    result=asyncio.run(memory_context.candidates(gateway,req,0))
    assert result['items']==[{'key':'style','quote':'I prefer concise answers.','kind':'preference'}]


def test_v2_assembly_preserves_dialogue_and_appends_current_turn_once(gateway,monkeypatch):
    monkeypatch.delenv('CREW_MEMORY_EMBED_MODEL',raising=False)
    with closing(gateway['db']()) as c,c:
        _,boundary=turn(c,'Draft the opening.','Here is an opening draft.')
        previous=[dict(row) for row in c.execute('SELECT role,content FROM messages ORDER BY id')]
    plan={'engine':'v2','enabled':[],'plugins':[],'github_repos':[],'instructions':'','history_through':boundary}
    req=SimpleNamespace(project_id='personal',conversation_id='chat',model='fixture',context=4096,output_tokens=512,
                        context_mode='recent',content='Make that draft shorter.',file_ids=[],web_search=False,python=False,_plan=plan)
    retained,note,meta,_=asyncio.run(memory_context.assemble(gateway,req,plan,previous))
    assert retained==previous and meta['historical_receipts']==[]
    with closing(gateway['db']()) as c:
        _,_,messages=asyncio.run(memory_context.research_chat.prepare(req,c,[{'role':'system','content':note}]+retained))
    dialogue=[m for m in messages if m['role']!='system']
    assert dialogue==previous+[{'role':'user','content':req.content}]


def test_post_summary_rechecks_live_memory_and_receipt_grants(gateway,monkeypatch):
    monkeypatch.delenv('CREW_MEMORY_EMBED_MODEL',raising=False)
    monkeypatch.setattr(memory_context.github_tools,'configured',lambda *_:True)
    monkeypatch.setattr(memory_context.github_tools,'allowed',lambda *_:REPOS)
    with closing(gateway['db']()) as c,c:
        _,boundary=turn(c,'Earlier user statement.','Old answer.',[github({'repositories':[REPOS[0]]})])
        previous=[dict(row) for row in c.execute('SELECT role,content FROM messages ORDER BY id')]
        old=memory_store.save(c,'personal','style','I prefer detailed answers.',kind='preference')
        revision=memory_store.epoch(c,'personal')
    original=memory_context.historical_context
    observed=[]
    def context(*a,**kw):
        result=original(*a,**kw)
        observed.append(result)
        return result
    monkeypatch.setattr(memory_context,'historical_context',context)
    async def summarize(*a,**kw):
        with closing(gateway['db']()) as c,c:
            memory_store.remove(c,'personal',old['id'],old['version'])
            c.execute('UPDATE projects SET settings=? WHERE id=?',
                      (json.dumps({'plugins':[],'memory_mode':'off'}),'personal'))
        return None,[]
    monkeypatch.setattr(memory_context,'summarize',summarize)
    req=SimpleNamespace(project_id='personal',conversation_id='chat',model='fixture',context=4096,output_tokens=512,
                        context_mode='summary',content='Continue.',file_ids=[],web_search=False,python=False)
    plan={'engine':'v2','enabled':['github'],'plugins':[],'github_repos':REPOS,'instructions':'','history_through':boundary}
    _,note,meta,_=asyncio.run(memory_context.assemble(gateway,req,plan,previous))
    assert any(REPOS[0] in text for text,_ in observed)
    assert REPOS[0] not in note and old['text'] not in note
    assert meta['mode']=='off' and meta['revision']>revision
    assert meta['used']==[] and meta['historical_receipts']==[]


def test_v2_missing_frozen_boundary_never_summarizes_live_turns(gateway,monkeypatch):
    monkeypatch.delenv('CREW_MEMORY_EMBED_MODEL',raising=False)
    with closing(gateway['db']()) as c,c:
        turn(c,'Future user statement.','Future answer.')
    async def unexpected(*a,**kw):
        pytest.fail('A V2 run without a frozen boundary must not generate a live summary.')
    monkeypatch.setattr(memory_context,'summarize',unexpected)
    req=SimpleNamespace(project_id='personal',conversation_id='chat',model='fixture',context=4096,output_tokens=512,
                        context_mode='summary',content='Continue.',file_ids=[],web_search=False,python=False)
    plan={'engine':'v2','enabled':[],'plugins':[],'github_repos':[],'instructions':''}
    _,note,meta,_=asyncio.run(memory_context.assemble(gateway,req,plan,[]))
    assert 'Future user' not in note and meta['summary'] is None
    assert any('Frozen history boundary unavailable' in w for w in meta['warnings'])


def test_legacy_summary_keeps_assistant_draft_continuity(gateway,monkeypatch):
    with closing(gateway['db']()) as c,c:
        _,boundary=turn(c,'Draft an introduction.','Earlier draft for revision.')
    async def complete(*args):
        payload=json.loads(args[2][1]['content'])
        assert [r['role'] for r in payload['completed_turns']]==['user','assistant']
        assert 'Earlier draft for revision.' in str(payload)
        return {'summary':'Draft an introduction; earlier draft.'},{}
    monkeypatch.setattr(memory_context.model_backend,'complete_json',complete)
    req=SimpleNamespace(conversation_id='chat',project_id='personal',context=4096,output_tokens=512,model='fixture')
    summary,_=asyncio.run(memory_context.summarize(gateway,req,boundary+1,1024))
    assert summary['source_policy']=='mixed-legacy'


def test_legacy_automatic_recall_checks_original_scope_not_just_clipped_quote(gateway):
    with closing(gateway['db']()) as c,c:
        text='the deployment target is read-only'
        uid,_=turn(c,'For this test, '+text+'.','Understood.')
        assert memory_grounding.durable_quote(text)
        old=memory_store.save(c,'personal','target',text,origin='automatic',
                              conversation_id='chat',message_id=uid)
        assert old['id'] not in [m['id'] for m in memory_store.recall(c,'personal','deployment target',4096)]
        assert old['id'] not in [m['id'] for m in memory_semantic.corpus(c,'personal','fixture')[0]]
        assert old['id'] not in [m['id'] for m in memory_semantic.candidates(c,'personal',[])]
