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


def test_orion_followups_preserve_transcript_and_commit_resolved_memory(gateway,monkeypatch):
    import betelgeuse_backend
    monkeypatch.delenv('CREW_MEMORY_EMBED_MODEL',raising=False)
    source="I'm planning a project called Project Orion. Its budget is $4,500, its deadline is February 15, and Sarah is the project manager."
    correction="Actually, increase the budget by 20% and move the deadline to March 1. Who’s managing the project now?"
    first=[
        {'key':'project_orion_budget','quote':'Its budget is $4,500','kind':'fact'},
        {'key':'project_orion_deadline','quote':'its deadline is February 15','kind':'fact'},
        {'key':'project_orion_manager','quote':'Sarah is the project manager','kind':'fact'},
    ]
    with closing(gateway['db']()) as c,c:
        uid,boundary=turn(c,source,'Okay; I can help.')
        assert len(memory_store.capture(c,'personal','chat',uid,first,source,0))==3
        previous=[dict(row) for row in c.execute('SELECT role,content FROM messages ORDER BY id')]
    plan={'engine':'v2','enabled':[],'plugins':[],'github_repos':[],'instructions':'Be clear.','history_through':boundary}
    req=SimpleNamespace(project_id='personal',conversation_id='chat',model='fixture',context=4096,output_tokens=512,
                        context_mode='recent',content='Create a brief project summary using the information I just provided.',
                        file_ids=[],web_search=False,python=False,_plan=plan)
    retained,note,meta,_=asyncio.run(memory_context.assemble(gateway,req,plan,previous))
    assert retained==previous
    with closing(gateway['db']()) as c:
        _,_,messages=asyncio.run(memory_context.research_chat.prepare(req,c,[{'role':'system','content':note}]+retained))
    converted=betelgeuse_backend.convert_messages([{'role':'system','content':'Gateway policy.'}]+messages)
    assert [m['role'] for m in converted]==['system','user','assistant','user']
    assert 'Gateway policy.' in converted[0]['content'] and 'Be clear.' in converted[0]['content']
    assert 'unchanged details remain in effect' in converted[0]['content']
    assert converted[1:]==previous+[{'role':'user','content':req.content}]
    # Even an extraction model that mistakenly returns raw relative commands
    # cannot overwrite a standalone value. Actual math/literal replacement
    # is deterministic and independent of answering-model claims.
    async def extract(*_):
        return {'memories':[
            {'key':'project_orion_budget','quote':'increase the budget by 20%','kind':'fact'},
            {'key':'project_orion_deadline','quote':'move the deadline to March 1','kind':'fact'}
        ]},{}
    monkeypatch.setattr(memory_context.model_backend,'complete_json',extract)
    with closing(gateway['db']()) as c,c:
        turn(c,req.content,'An incorrect answer lacking details.')
        uid2,boundary2=turn(c,correction,'The new budget is $5,400; manager missing.')
        revision=memory_store.epoch(c,'personal')
    req.content=correction
    extracted=asyncio.run(memory_context.candidates(gateway,req,revision,uid2))
    assert len(extracted['items'])==2 and all(item['correction'] for item in extracted['items'])
    with closing(gateway['db']()) as c,c:
        saved=memory_store.capture(c,'personal','chat',uid2,extracted['items'],correction,revision)
        assert len(saved)==2
        all_notes={m['key']:m for m in memory_store.listing(c,'personal')['items']}
        assert all_notes['project_orion_budget']['text']=='Its budget is $5,400'
        assert all_notes['project_orion_deadline']['text']=='project orion deadline: March 1'
        assert all_notes['project_orion_manager']['text']=='Sarah is the project manager'
        provenance=json.loads(all_notes['project_orion_budget']['derivation_json'])
        assert provenance['basis_message_id']==uid and provenance['basis_text']=='Its budget is $4,500'
        assert provenance['quote']=='Actually, increase the budget by 20%'
        assert all(memory_store.recallable(m,c) for m in all_notes.values())
        assert len(memory_store.recall(c,'personal','What do you remember?',4096))==3
        assert memory_store.capture(c,'personal','chat',uid2,extracted['items'],correction,memory_store.epoch(c,'personal'))==[]
        # The same facts remain visible to the next model even if retrieval
        # returns nothing; the full transcript includes the original user
        # facts AND their correction, irrespective of faulty assistant claims.
        previous=[dict(row) for row in c.execute('SELECT role,content FROM messages ORDER BY id')]
    monkeypatch.delenv('CREW_MEMORY_EMBED_MODEL',raising=False)
    monkeypatch.setattr(memory_store,'recall',lambda *args:pytest.fail('Keyword retrieval must not run'))
    plan['history_through']=boundary2;req.content='Summarize the updated plan.'
    retained,note,meta,_=asyncio.run(memory_context.assemble(gateway,req,plan,previous))
    assert not meta['used'] and retained==previous
    assert retained[0]['content']==source and retained[-2]['content']==correction


def test_relative_updates_require_unique_target_and_valid_source(gateway):
    with closing(gateway['db']()) as c,c:
        base='Alpha quota is 100 widgets. Beta quota is 900 widgets.'
        uid,_=turn(c,base,'Okay.')
        memory_store.capture(c,'personal','chat',uid,[
            {'key':'alpha_quota','quote':'Alpha quota is 100 widgets.'},
            {'key':'beta_quota','quote':'Beta quota is 900 widgets.'}
        ],base,0)
        correction='Increase the quota by 10%.'
        uid2,_=turn(c,correction,'Okay.')
        assert not memory_store.correction_updates(c,'personal','chat',uid2,correction)
        specific='Increase Alpha quota by 10%.'
        uid3,_=turn(c,specific,'Okay.')
        proposal=[{'key':'alpha_quota','quote':specific,'correction':True}]
        changed=memory_store.capture(c,'personal','chat',uid3,proposal,specific,memory_store.epoch(c,'personal'))
        assert len(changed)==1 and changed[0]['text']=='Alpha quota is 110 widgets.'
        # A later edit removes derived-source dependencies and stays manual.
        manual=memory_store.edit(c,'personal',changed[0]['id'],changed[0]['version'],'Alpha quota is 200 widgets.')
        assert manual['derivation_json'] is None
        uid4,_=turn(c,specific,'Okay.')
        assert not memory_store.capture(c,'personal','chat',uid4,proposal,specific,memory_store.epoch(c,'personal'))
        # The original source turn no longer owns the manually edited note.
        c.execute('DELETE FROM messages WHERE id=?',(uid,))
        assert memory_store.get(c,'personal',manual['id'])['text']=='Alpha quota is 200 widgets.'


def test_derived_memory_is_forgotten_with_any_numeric_basis_source(gateway):
    with closing(gateway['db']()) as c,c:
        starting='Inventory is 20 devices.'
        first,_=turn(c,starting,'Okay.')
        memory_store.capture(c,'personal','chat',first,[{'key':'inventory','quote':starting}],starting,0)
        for command in ('Increase inventory by 50%.','Reduce inventory by 20%.'):
            uid,_=turn(c,command,'Okay.')
            candidate=[{'key':'inventory','quote':command,'correction':True}]
            assert memory_store.capture(c,'personal','chat',uid,candidate,command,memory_store.epoch(c,'personal'))
        assert memory_store.listing(c,'personal')['items'][0]['text']=='Inventory is 24 devices.'
        c.execute('DELETE FROM messages WHERE id=?',(first,))
        assert memory_store.listing(c,'personal')['items']==[]


def test_legacy_relative_notes_are_quarantined_without_destructive_migration(gateway):
    with closing(gateway['db']()) as c,c:
        source='Actually, increase the budget by 20% and move the deadline to March 1.'
        uid,_=turn(c,source,'Okay.')
        # Simulate v0.18.1 saved automatic captures without a resolved basis.
        old=memory_store.save(c,'personal','project_orion_budget','increase the budget by 20%',
                              origin='automatic',conversation_id='chat',message_id=uid)
        old_date=memory_store.save(c,'personal','project_orion_deadline','move the deadline to March 1',
                                   origin='automatic',conversation_id='chat',message_id=uid)
        memory_store.schema(c)  # additive migration remains idempotent
        assert {r['id'] for r in memory_store.listing(c,'personal')['items']}=={old['id'],old_date['id']}
        assert not memory_store.recall(c,'personal','Project Orion budget deadline',4096)
        assert not memory_semantic.corpus(c,'personal','fixture')[0]
        # User-managed corrections restore eligibility.
        fixed=memory_store.edit(c,'personal',old['id'],old['version'],'Project Orion budget is $5,400.')
        assert [m['id'] for m in memory_semantic.corpus(c,'personal','fixture')[0]]==[fixed['id']]


def test_fresh_chat_can_recall_resolved_values_without_original_conversation(gateway,monkeypatch):
    # Explicit semantic test fixture; no lexical fallback is permitted.
    monkeypatch.setenv('CREW_MEMORY_EMBED_MODEL','fixture-embedding')
    async def embed(_endpoint,_model,texts):
        return [[1,0,0] if i==0 else ([.8,.6,0] if 'budget' in t else [.8,0,.6])
                for i,t in enumerate(texts)]
    monkeypatch.setattr(memory_semantic,'embeddings',embed)
    monkeypatch.setattr(memory_store,'recall',lambda *a:pytest.fail('Keyword retrieval must not run'))
    with closing(gateway['db']()) as c,c:
        base='The Apollo budget is $800. The Apollo lead is Sam.'
        uid,_=turn(c,base,'Okay.')
        memory_store.capture(c,'personal','chat',uid,[
            {'key':'apollo_budget','quote':'The Apollo budget is $800.'},
            {'key':'apollo_lead','quote':'The Apollo lead is Sam.'}
        ],base,0)
        correction='Increase the Apollo budget by 25%.'
        uid2,_=turn(c,correction,'Okay.')
        assert memory_store.capture(c,'personal','chat',uid2,[
            {'key':'apollo_budget','quote':correction,'correction':True}
        ],correction,memory_store.epoch(c,'personal'))
    req=SimpleNamespace(project_id='personal',conversation_id=None,model='fixture',context=4096,
                        output_tokens=512,context_mode='recent',content='Summarize the Apollo budget and lead.',
                        file_ids=[],web_search=False,python=False)
    plan={'engine':'v2','enabled':[],'plugins':[],'github_repos':[],'instructions':''}
    retained,note,meta,_=asyncio.run(memory_context.assemble(gateway,req,plan,[]))
    assert retained==[] and len(meta['used'])==2
    assert meta['retrieval']['method']=='semantic'
    assert 'The Apollo budget is $1000.' in note and 'The Apollo lead is Sam.' in note
    assert 'increase the Apollo budget' not in note


def test_v2_unavailable_semantic_never_substitutes_keyword_search(gateway,monkeypatch):
    monkeypatch.delenv('CREW_MEMORY_EMBED_MODEL',raising=False)
    with closing(gateway['db']()) as c,c:
        memory_store.save(c,'personal','private_budget','Private budget is $8,999.')
        _,boundary=turn(c,'Draft a short opening.','Here is a draft.')
        previous=[dict(row) for row in c.execute('SELECT role,content FROM messages ORDER BY id')]
    monkeypatch.setattr(memory_store,'recall',lambda *a:pytest.fail('Keyword retrieval must not run'))
    plan={'engine':'v2','enabled':[],'plugins':[],'github_repos':[],'instructions':'','history_through':boundary}
    req=SimpleNamespace(project_id='personal',conversation_id='chat',model='fixture',context=4096,
                        output_tokens=512,context_mode='recent',content='What is the private budget?',
                        file_ids=[],web_search=False,python=False)
    retained,note,meta,_=asyncio.run(memory_context.assemble(gateway,req,plan,previous))
    assert retained==previous
    assert meta['retrieval']['method']=='unavailable'
    assert meta['used']==[] and '$8,999' not in note
    assert any('Semantic memory unavailable' in w for w in meta['warnings'])
