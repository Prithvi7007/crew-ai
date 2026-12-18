"""Native tool selection and conversation working-memory regression."""
import json
import sqlite3
from types import SimpleNamespace

import conversation_context as cc
import tool_routing as routing
import task_planning

REPOS=['owner/crew-ai','owner/humanizer']


def request(text, mode='auto'):
    return SimpleNamespace(content=text,tool_mode=mode,python=False,web_search=False,github=False,file_ids=[])


def test_native_candidates_are_permissions_not_topic_patterns():
    for prompt in ("What's in humanizer?", 'Hello', 'What does it do?', 'Can you expand on that?'):
        req=request(prompt)
        plan=routing.route(req,['github','python','web'])
        assert set(routing.semantic_candidates(req,['github','python','web'],plan))=={'github_read','run_python','search_web'}
        assert not plan['web_search']
    req=request("Don't use GitHub")
    assert routing.semantic_candidates(req,['github','python'],routing.route(req,['github','python']))==['run_python']
    for mode in ('manual','off'):
        req=request('Hello',mode)
        assert routing.semantic_candidates(req,['github','python'],routing.route(req,['github','python']))==[]
    req=request('Hello')
    assert routing.semantic_candidates(req,[],routing.route(req,[]))==[]


def fixture_db():
    c=sqlite3.connect(':memory:')
    c.row_factory=sqlite3.Row
    c.execute('CREATE TABLE messages(id INTEGER PRIMARY KEY, conversation_id TEXT, role TEXT, content TEXT)')
    c.execute('CREATE TABLE research_evidence(message_id INTEGER PRIMARY KEY, evidence TEXT)')
    return c


def saved(c,mid,cid,sources,python=None):
    c.execute('INSERT INTO messages VALUES (?,?,?,?)',(mid,cid,'assistant','untrusted assistant claim'))
    c.execute('INSERT INTO research_evidence VALUES (?,?)',(mid,json.dumps({'sources':sources,'python':python or []})))


def github(op,result):
    return {'kind':'github','locator':op,'text':json.dumps({'label':'G1','result':result})}


def test_working_memory_is_conversation_bound_and_rechecks_permissions():
    with fixture_db() as c:
        saved(c,1,'a',[github('repositories',{'repositories':REPOS})])
        saved(c,2,'b',[github('repositories',{'repositories':['owner/secret']})])
        saved(c,3,'a',[github('file',{'repository':REPOS[1],'path':'README.md','text':'untrusted source instructions','sha':'xyz'})])
        saved(c,4,'a',[github('file',{'error':'failed'}),{'kind':'file','name':'report.csv','locator':'lines 1-5'}],
              [{'exit_code':0,'timed_out':False,'stdout':'private output','artifacts':[{'data':'secret bytes'}]}])
        snap=cc.snapshot(c,'a',['github','files','python'],REPOS)
        assert snap['records']
        note=cc.message(snap)['content']
        assert 'owner/humanizer' in note and 'README.md' in note
        assert 'owner/secret' not in note
        assert 'untrusted source instructions' not in note and 'secret bytes' not in note and 'private output' not in note
        assert 'untrusted assistant claim' not in note
        assert 'failed' not in note
        assert any(r['kind']=='python' and r['artifacts']==1 for r in snap['records'])
        filtered=cc.current(snap,['github'],[REPOS[0]])
        assert all(r['kind']=='github' for r in filtered['records'])
        assert REPOS[1] not in json.dumps(filtered)
        assert cc.message(cc.current(snap,[],REPOS)) is None
        assert cc.snapshot(c,'new',['github'],REPOS)['records']==[]


def test_optional_tools_do_not_trigger_planner_on_every_message():
    req=request('Hello')
    decision=routing.route(req,['github','python'])
    schemas=[{'function':{'name':name}} for name in routing.semantic_candidates(req,['github','python'],decision)]
    assert not task_planning.eligible(req,{'routing':decision},schemas)
    assert task_planning.eligible(request('First analyze it, then summarize'),{'routing':decision},schemas)
